# file_transfer.py
import os
import threading
import uuid
import shutil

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

    def send_file_async(
        self, peer_id: str, file_path: str, cleanup_after: bool = False
    ) -> Optional[str]:
        """Khởi chạy luồng gửi file riêng biệt, trả về transfer_id."""
        if not os.path.isfile(file_path):
            self._emit(Event("FILE_ERROR", {"peer_id": peer_id, "message": "Không tìm thấy tệp tin."}))
            return None

        transfer_id = uuid.uuid4().hex[:10]
        filename = os.path.basename(file_path)
        file_size = os.path.getsize(file_path)

        threading.Thread(
            target=self._send_worker,
            args=(transfer_id, peer_id, file_path, filename, file_size, cleanup_after),
            name=f"FileSender-{filename}",
            daemon=True,
        ).start()
        return transfer_id

    def _send_worker(
        self,
        transfer_id: str,
        peer_id: str,
        file_path: str,
        filename: str,
        file_size: int,
        cleanup_after: bool = False,
    ) -> None:
        try:
            ok = self.transport.send_packet(
                peer_id,
                "FILE_START",
                {"transfer_id": transfer_id, "filename": filename, "file_size": file_size},
            )
            if not ok:
                self._emit(Event("FILE_ERROR", {"peer_id": peer_id, "transfer_id": transfer_id, "message": "Mất kết nối khi bắt đầu gửi tệp."}))
                return

            sent_bytes = 0
            last_reported_percent = 0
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
                    # Chỉ phát sự kiện khi phần trăm thực sự thay đổi
                    if percent > last_reported_percent:
                        last_reported_percent = percent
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

            self.transport.send_packet(peer_id, "FILE_END", {"transfer_id": transfer_id})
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
            self.transport.send_packet(peer_id, "FILE_CANCEL", {"transfer_id": transfer_id})
            self._emit(
                Event(
                    "FILE_ERROR",
                    {
                        "transfer_id": transfer_id,
                        "peer_id": peer_id,
                        "filename": filename,
                        "message": f"Gửi tệp thất bại: {exc}",
                    },
                )
            )
        finally:
            # Xóa thư mục tạm p2p_upload_... sau khi gửi xong hoặc gặp lỗi
            if cleanup_after:
                shutil.rmtree(os.path.dirname(file_path), ignore_errors=True)

    def handle_file_packet(self, peer_id: str, pkt_type: str, meta: dict, binary_data: bytes) -> None:
        tid = meta.get("transfer_id")
        if not tid:
            return

        if pkt_type == "FILE_START":
            os.makedirs(self.download_dir, exist_ok=True)
            raw_name = os.path.basename(meta.get("filename", "unnamed.bin"))
            file_size = int(meta.get("file_size", 0))
            part_path = os.path.join(self.download_dir, f"_part_{tid}_{raw_name}")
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
            should_emit = False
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
                if percent > session["last_percent"]:
                    session["last_percent"] = percent
                    should_emit = True

            if should_emit:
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
                session = self._incoming.pop(tid, None)
            if not session:
                return
            session["fh"].close()
            final_path = self._resolve_unique_path(session["filename"])
            os.replace(session["part_path"], final_path)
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


