import argparse
import datetime
import ipaddress
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional
from core.chat import ChatTransport
from core.discovery import DiscoveryService
from core.file_transfer import FileTransferService
from core.models import Event
from web.web_app import WebAppServer


class P2PApplication:
    def __init__(self, name: str, tcp_port: int, udp_port: int, web_port: int, bcast: str = "255.255.255.255", ui: str = "web"):
        self.peer_id = uuid.uuid4().hex[:8]
        self.name = name
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.web_port = web_port
        self._stopped = False
        self._event_handler: Optional[Callable[[Event], None]] = None

        self._state_lock = threading.Lock()
        # Đảm bảo thứ tự nhận tin và chọn hội thoại khi gửi lên giao diện, nằm ngoài state lock
        self._conversation_lock = threading.RLock()
        self.active_peer_id: Optional[str] = None
        self.messages: Dict[str, List[Dict[str, Any]]] = {}
        self.transfers: Dict[str, Dict[str, Any]] = {}

        self.discovery = DiscoveryService(
            my_peer_id=self.peer_id,
            my_name=self.name,
            my_tcp_port=self.tcp_port,
            udp_port=self.udp_port,
            event_callback=self.route_event,
            bcast=bcast,
        )
        self.transport = ChatTransport(
            my_peer_id=self.peer_id,
            my_name=self.name,
            tcp_port=self.tcp_port,
            event_callback=self.route_event,
        )
        self.file_service = FileTransferService(
            transport=self.transport,
            download_dir="downloads",
            event_callback=self.route_event,
        )
        self.web_app = WebAppServer(
            host="127.0.0.1",
            port=self.web_port,
            api_handlers={
                "get_state": self.get_state,
                "refresh_peers": self.refresh_peers,
                "select_peer": self.select_peer,
                "send_message": self.send_message,
                "send_file": self.send_file,
                "set_status": self.set_status,
                "leave_chat": self.leave_chat,
            },
        ) if ui == "web" else None
        if self.web_app:
            self.set_event_handler(self.web_app.push_event)

    def set_event_handler(self, handler: Optional[Callable[[Event], None]]) -> None:
        self._event_handler = handler

    def start(self) -> None:
        try:
            self.transport.start()
            self.discovery.start()
            if self.web_app:
                self.web_app.start()
        except BaseException:
            self.stop()
            raise
        if self.web_app:
            print(f"[*] Peer '{self.name}' (ID: {self.peer_id}) đã khởi động:")
            print(f"    - TCP Socket : 0.0.0.0:{self.tcp_port}")
            print(f"    - UDP Beacon : 0.0.0.0:{self.udp_port}")
            print(f"    - Web UI     : http://127.0.0.1:{self.web_port}")

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self.web_app:
            self.web_app.stop()
        self.discovery.stop()
        self.transport.stop()
        self.file_service.stop()
        self.set_event_handler(None)

    def _notify_interface(self, event: Event) -> None:
        handler = self._event_handler
        if handler:
            handler(event)

    def route_event(self, event: Event) -> None:
        etype = event.type
        p = event.payload

        if etype == "PEER_CONNECTED":
            pid = p["peer_id"]
            with self._conversation_lock:
                if "ip" in p:
                    self.discovery.upsert_peer_from_tcp(pid, name=p.get("name", ""), ip=p["ip"], tcp_port=p.get("tcp_port"))
                else:
                    self.discovery.mark_peer_connected(pid, True)
                self._append_system_msg(pid, "Đã thiết lập kết nối TCP.")
                self._notify_interface(event)
            return

        elif etype == "PEER_IDENTIFIED":
            pid = p["peer_id"]
            with self._conversation_lock:
                if self.transport.is_connected(pid):
                    self.discovery.upsert_peer_from_tcp(pid, name=p.get("name", ""), ip=p["ip"], tcp_port=p.get("tcp_port"))
            return

        elif etype == "PEER_DISCONNECTED":
            pid = p["peer_id"]
            with self._conversation_lock:
                self.discovery.mark_peer_connected(pid, False)
                with self._state_lock:
                    if self.web_app is None and self.active_peer_id == pid:
                        self.active_peer_id = None
                self.file_service.cleanup_peer_transfers(pid)
                self._append_system_msg(pid, "Đối tác đã ngắt kết nối TCP.")
                self._notify_interface(event)
            return

        elif etype == "MSG_RECEIVED":
            pid = p["peer_id"]
            with self._conversation_lock:
                with self._state_lock:
                    is_current = self.active_peer_id == pid
                    self.messages.setdefault(pid, []).append({
                        "kind": "text", "sender": "them", "text": p["text"],
                        "time": self._now_str(), "unread": not is_current,
                    })
                    p["is_active"] = is_current
                    p["unread_count"] = 0 if is_current else self.discovery.increment_unread(pid)
                self._notify_interface(event)
            return

        elif etype == "FILE_PACKET_RECEIVED":
            self.file_service.handle_file_packet(
                p["peer_id"], p["pkt_type"], p["meta"], p["binary_data"]
            )
            return

        elif etype == "FILE_PROGRESS":
            tid = p["transfer_id"]
            pid = p["peer_id"]
            with self._state_lock:
                is_new = tid not in self.transfers
                self.transfers[tid] = p
                if is_new:
                    self.messages.setdefault(pid, []).append(
                        {
                            "kind": "file",
                            "transfer_id": tid,
                            "sender": "me" if p["direction"] == "outgoing" else "them",
                            "time": self._now_str(),
                        }
                    )
                    if p["direction"] == "incoming" and self.active_peer_id != pid:
                        self.discovery.increment_unread(pid)

        elif etype == "FILE_ERROR":
            pid = p.get("peer_id")
            if pid:
                self._append_system_msg(pid, f"[Lỗi tệp] {p.get('message')}")

        self._notify_interface(event)

    def get_state(self) -> Dict[str, Any]:
        peers = [peer.to_dict() for peer in self.discovery.get_peers()]
        with self._state_lock:
            return {
                "me": {
                    "peer_id": self.peer_id,
                    "name": self.name,
                    "tcp_port": self.tcp_port,
                    "udp_port": self.udp_port,
                    "status": self.discovery.status,
                },
                "peers": peers,
                "active_peer_id": self.active_peer_id,
                "messages": self.messages,
                "transfers": self.transfers,
            }

    def refresh_peers(self) -> Dict[str, Any]:
        self.discovery.broadcast_now()
        return {"peers": [p.to_dict() for p in self.discovery.get_peers()]}

    def select_peer(self, peer_id: str) -> Dict[str, Any]:
        peer = self.discovery.get_peer(peer_id)
        if not peer:
            return {"ok": False, "error": "Không tìm thấy người dùng."}
        if peer.status == "offline":
            return {"ok": False, "error": f"{peer.name} hiện đang ngoại tuyến (offline)."}

        if not self.transport.is_connected(peer_id):
            ok = self.transport.connect_to_peer(peer)
            if not ok:
                return {
                    "ok": False,
                    "error": f"Không thể mở kết nối TCP tới {peer.name} ({peer.ip}:{peer.tcp_port}).",
                }

        with self._conversation_lock:
            if not self.transport.is_connected(peer_id):
                return {"ok": False, "error": f"Mất kết nối TCP tới {peer.name}."}
            with self._state_lock:
                self.active_peer_id = peer_id
                unread_messages = []
                for message in self.messages.get(peer_id, []):
                    if (message.get("kind") == "text"
                            and message.get("sender") == "them"
                            and message.get("unread")):
                        message["unread"] = False
                        unread_messages.append(message.copy())
                self.discovery.reset_unread(peer_id)
            self._notify_interface(Event("CHAT_SELECTED", {
                "peer_id": peer_id, "unread_messages": unread_messages,
                "unread_count": len(unread_messages),
            }))
        return {"ok": True}

    def send_message(self, peer_id: str, text: str) -> Dict[str, Any]:
        clean = text.strip()
        if not clean:
            return {"ok": False}
        ok = self.transport.send_packet(
            peer_id,
            "MSG",
            {"msg_id": uuid.uuid4().hex[:8]},
            binary_data=clean.encode("utf-8"),
        )
        if not ok:
            return {"ok": False, "error": "Gửi tin nhắn thất bại (mất kết nối)."}

        self._append_message(peer_id, "me", clean)
        self._notify_interface(Event("MSG_SENT", {"peer_id": peer_id}))
        return {"ok": True}

    def send_file(self, peer_id: str, file_path: str, *, cleanup_after: bool = False) -> Dict[str, Any]:
        peer = self.discovery.get_peer(peer_id)
        if not peer or peer.status == "offline" or not self.transport.is_connected(peer_id):
            return {"ok": False, "error": "Peer is offline or no longer connected. Select the peer again."}
        try:
            tid = self.file_service.send_file_async(peer_id, file_path, cleanup_after=cleanup_after)
        except Exception as exc:
            return {"ok": False, "error": f"Could not start file transfer: {exc}"}
        return {"ok": tid is not None, "transfer_id": tid,
                "error": None if tid is not None else "Could not start file transfer."}

    def leave_chat(self, peer_id: str) -> Dict[str, Any]:
        if self.transport.is_connected(peer_id):
            self.transport.disconnect_peer(peer_id, send_bye=True)
        with self._conversation_lock:
            with self._state_lock:
                if self.active_peer_id == peer_id:
                    self.active_peer_id = None
            self._notify_interface(Event("CHAT_LEFT", {"peer_id": peer_id}))
        return {"ok": True}

    def set_status(self, status: str) -> Dict[str, Any]:
        if status not in ("online", "away"):
            return {"ok": False, "error": "Trạng thái không hợp lệ. Chỉ chấp nhận online hoặc away."}
        self.discovery.set_status(status)
        self._notify_interface(Event("STATUS_CHANGED", {"status": status}))
        return {"ok": True}

    def _append_message(self, peer_id: str, sender: str, text: str) -> None:
        with self._state_lock:
            self.messages.setdefault(peer_id, []).append(
                {"kind": "text", "sender": sender, "text": text, "time": self._now_str()}
            )

    def _append_system_msg(self, peer_id: str, text: str) -> None:
        with self._state_lock:
            self.messages.setdefault(peer_id, []).append(
                {"kind": "system", "sender": "system", "text": text, "time": self._now_str()}
            )

    @staticmethod
    def _now_str() -> str:
        return datetime.datetime.now().strftime("%H:%M:%S")


def _ipv4_address(value: str) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ipaddress.AddressValueError:
        raise argparse.ArgumentTypeError(f"Invalid IPv4 broadcast address: {value!r}")


def _display_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise argparse.ArgumentTypeError("Display name must not be blank.")
    return name.replace("|", "_")


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="LAN P2P Chat & File Sharing")
    parser.add_argument("--name", required=True, type=_display_name, help="Tên hiển thị của người dùng")
    parser.add_argument("--port", type=int, default=5001, help="Cổng lắng nghe TCP")
    parser.add_argument("--udp-port", type=int, default=9999, help="Cổng UDP Broadcast")
    parser.add_argument("--web-port", type=int, default=8001, help="Cổng giao diện Web")
    parser.add_argument("--bcast", type=_ipv4_address, default="255.255.255.255", help="Địa chỉ IPv4 đích UDP Broadcast")
    parser.add_argument("--ui", choices=("cli", "web"), default="web", help="Giao diện người dùng (mặc định: web)")
    args = parser.parse_args(argv)

    if args.ui == "cli":
        try:
            from cli import TerminalUI
        except ModuleNotFoundError as exc:
            if exc.name and exc.name.split(".")[0] == "prompt_toolkit":
                parser.exit(1, "CLI mode requires prompt_toolkit. Install it with: python -m pip install -r requirements.txt\n")
            raise

    app = P2PApplication(name=args.name, tcp_port=args.port, udp_port=args.udp_port, web_port=args.web_port, bcast=args.bcast, ui=args.ui)
    if args.ui == "cli":
        TerminalUI(app).run()
        return

    try:
        app.start()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[*] Đang tắt ứng dụng...")
    finally:
        app.stop()


if __name__ == "__main__":
    main()
