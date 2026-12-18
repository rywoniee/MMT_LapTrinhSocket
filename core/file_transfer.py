import os
import threading
import uuid

from typing import Any, Callable, Dict, Optional
from core.chat import ChatTransport
from core.models import Event

CHUNK_SIZE = 32 * 1024  # 32KB mỗi chunk giúp chat xen kẽ mượt mà


class FileTransferService:
    def __init__(
        self,
        transport: ChatTransport,
        download_dir: str = "downloads",
        event_callback: Optional[Callable[[Event], None]] = None,
    ):
        self.transport = transport
        self.download_dir = download_dir
        self.event_callback = event_callback
        os.makedirs(self.download_dir, exist_ok=True)

        self._incoming: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._workers = []

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join()
        with self._lock:
            tids = list(self._incoming)
            self._workers.clear()
        for tid in tids:
            self._cleanup_incomplete(tid, "Ứng dụng đang tắt.")

    def send_file_async(self, peer_id: str, file_path: str, cleanup_after: bool = False) -> Optional[str]:
        """Khởi chạy luồng gửi file riêng biệt, trả về transfer_id."""
        if not os.path.isfile(file_path):
            self._emit(Event("FILE_ERROR", {"peer_id": peer_id, "message": "Không tìm thấy tệp tin."}))
            return None

        transfer_id = uuid.uuid4().hex[:10]
        filename = os.path.basename(file_path)
        file_size = os.path.getsize(file_path)

        worker = threading.Thread(
            target=self._send_worker,
            args=(transfer_id, peer_id, file_path, filename, file_size, cleanup_after),
            name=f"FileSender-{filename}",
            daemon=True,
        )
        with self._lock:
            if self._stopping.is_set():
                return None
            worker.start()
            self._workers.append(worker)
        return transfer_id

    def _send_worker(
        self, transfer_id: str, peer_id: str, file_path: str, filename: str, file_size: int,
        cleanup_after: bool = False,
    ) -> None:
        try:
            if self._stopping.is_set():
                raise ConnectionError("Ứng dụng đang tắt.")
            ok = self.transport.send_packet(
                peer_id,
                "FILE_START",
                {"transfer_id": transfer_id, "filename": filename, "file_size": file_size},
            )
            if not ok:
                raise ConnectionError("Mất kết nối khi bắt đầu gửi tệp.")

            sent_bytes = 0
            self._emit(
                Event(
                    "FILE_PROGRESS",
                    {
                        "transfer_id": transfer_id,
                        "peer_id": peer_id,
                        "direction": "outgoing",
                        "filename": filename,
                        "transferred": 0,
                        "total": file_size,
                        "percent": 0 if file_size > 0 else 100,
                        "status": "sending",
                    },
                )
            )
            with open(file_path, "rb") as f:
                while True:
                    if self._stopping.is_set():
                        raise ConnectionError("Ứng dụng đang tắt.")
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    ok = self.transport.send_packet(
                        peer_id,
                        "FILE_CHUNK",
                        {"transfer_id": transfer_id, "offset": sent_bytes},
                        binary_data=chunk,
                    )
                    if not ok:
                        raise ConnectionError("Đứt kết nối giữa chừng khi đang truyền tệp.")

                    sent_bytes += len(chunk)
                    percent = int((sent_bytes / file_size) * 100) if file_size > 0 else 100
                    self._emit(
                        Event(
                            "FILE_PROGRESS",
                            {
                                "transfer_id": transfer_id,
                                "peer_id": peer_id,
                                "direction": "outgoing",
                                "filename": filename,
                                "transferred": sent_bytes,
                                "total": file_size,
                                "percent": percent,
                                "status": "sending",
                            },
                        )
                    )

            if not self.transport.send_packet(peer_id, "FILE_END", {"transfer_id": transfer_id}):
                raise ConnectionError("Mất kết nối khi kết thúc gửi tệp.")
            self._emit(
                Event(
                    "FILE_PROGRESS",
                    {
                        "transfer_id": transfer_id,
                        "peer_id": peer_id,
                        "direction": "outgoing",
                        "filename": filename,
                        "transferred": file_size,
                        "total": file_size,
                        "percent": 100,
                        "status": "completed",
                    },
                )
            )
        except Exception as exc:
            try:
                self.transport.send_packet(peer_id, "FILE_CANCEL", {"transfer_id": transfer_id})
            except Exception:
                pass
            self._emit(
                Event(
                    "FILE_ERROR",
                    {
                        "transfer_id": transfer_id,
                        "peer_id": peer_id,
                        "direction": "outgoing",
                        "filename": filename,
                        "message": f"Gửi tệp thất bại: {exc}",
                    },
                )
            )
        finally:
            if cleanup_after:
                # Only caller-owned upload files and their now-empty directory are removed.
                try:
                    os.remove(file_path)
                except OSError:
                    pass
                try:
                    os.rmdir(os.path.dirname(file_path))
                except OSError:
                    pass

    def handle_file_packet(self, peer_id: str, pkt_type: str, meta: dict, binary_data: bytes) -> None:
        try:
            self._handle_file_packet(peer_id, pkt_type, meta, binary_data)
        except OSError as exc:
            tid = meta.get("transfer_id")
            reason = f"Không thể nhận tệp: {exc}"
            with self._lock:
                has_session = tid in self._incoming
            if has_session:
                self._cleanup_incomplete(tid, reason)
            else:
                self._emit(Event("FILE_ERROR", {
                    "transfer_id": tid, "peer_id": peer_id, "direction": "incoming",
                    "filename": os.path.basename(meta.get("filename", "unnamed.bin")),
                    "message": reason,
                }))

    def _handle_file_packet(self, peer_id: str, pkt_type: str, meta: dict, binary_data: bytes) -> None:
        tid = meta.get("transfer_id")
        if not tid:
            return

        if pkt_type == "FILE_START":
            os.makedirs(self.download_dir, exist_ok=True)
            raw_name = os.path.basename(meta.get("filename", "unnamed.bin"))
            file_size = int(meta.get("file_size", 0))
            part_path = os.path.join(self.download_dir, f".{tid}_{raw_name}.part")
            fh = open(part_path, "wb")
            with self._lock:
                self._incoming[tid] = {
                    "peer_id": peer_id,
                    "filename": raw_name,
                    "file_size": file_size,
                    "received": 0,
                    "last_percent": 0,
                    "part_path": part_path,
                    "fh": fh,
                }
            self._emit(
                Event(
                    "FILE_PROGRESS",
                    {
                        "transfer_id": tid,
                        "peer_id": peer_id,
                        "direction": "incoming",
                        "filename": raw_name,
                        "transferred": 0,
                        "total": file_size,
                        "percent": 0 if file_size > 0 else 100,
                        "status": "receiving",
                    },
                )
            )

        elif pkt_type == "FILE_CHUNK":
            with self._lock:
                session = self._incoming.get(tid)
                if not session:
                    return
                session["fh"].write(binary_data)
                session["received"] += len(binary_data)
                rec = session["received"]
                tot = session["file_size"]
                fname = session["filename"]
                percent = int((rec / tot) * 100) if tot > 0 else 100
                if percent <= session["last_percent"]:
                    return
                session["last_percent"] = percent
            self._emit(
                Event(
                    "FILE_PROGRESS",
                    {
                        "transfer_id": tid,
                        "peer_id": peer_id,
                        "direction": "incoming",
                        "filename": fname,
                        "transferred": rec,
                        "total": tot,
                        "percent": percent,
                        "status": "receiving",
                    },
                )
            )

        elif pkt_type == "FILE_END":
            with self._lock:
                session = self._incoming.get(tid)
            if not session:
                return
            session["fh"].close()
            final_path = self._resolve_unique_path(session["filename"])
            os.replace(session["part_path"], final_path)
            with self._lock:
                self._incoming.pop(tid, None)
            self._emit(
                Event(
                    "FILE_PROGRESS",
                    {
                        "transfer_id": tid,
                        "peer_id": peer_id,
                        "direction": "incoming",
                        "filename": os.path.basename(final_path),
                        "saved_path": final_path,
                        "transferred": session["received"],
                        "total": session["file_size"],
                        "percent": 100,
                        "status": "completed",
                    },
                )
            )

        elif pkt_type == "FILE_CANCEL":
            self._cleanup_incomplete(tid, "Người gửi đã hủy truyền tệp.")

    def cleanup_peer_transfers(self, peer_id: str) -> None:
        """Xóa các tệp đang tải dở nếu đối tác ngắt kết nối đột ngột (Mục 5.3 đề bài)."""
        with self._lock:
            tids = [tid for tid, s in self._incoming.items() if s["peer_id"] == peer_id]
        for tid in tids:
            self._cleanup_incomplete(tid, "Mất kết nối với đối tác, đã xóa tệp tải dở.")

    def _cleanup_incomplete(self, tid: str, reason: str) -> None:
        with self._lock:
            session = self._incoming.pop(tid, None)
        if session:
            try:
                session["fh"].close()
            except Exception:
                pass
            if os.path.exists(session["part_path"]):
                try:
                    os.remove(session["part_path"])
                except OSError:
                    pass
            self._emit(
                Event(
                    "FILE_ERROR",
                    {
                        "transfer_id": tid,
                        "peer_id": session["peer_id"],
                        "direction": "incoming",
                        "filename": session["filename"],
                        "message": reason,
                    },
                )
            )

    def _resolve_unique_path(self, filename: str) -> str:
        base, ext = os.path.splitext(filename)
        candidate = os.path.join(self.download_dir, filename)
        counter = 1
        while os.path.exists(candidate):
            candidate = os.path.join(self.download_dir, f"{base} ({counter}){ext}")
            counter += 1
        return candidate

    def _emit(self, event: Event) -> None:
        if self.event_callback:
            self.event_callback(event)
