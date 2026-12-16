# chat.py
import socket
import threading
from typing import Callable, Dict, Optional
from core.models import Event, Peer
from core.protocol import encode_tcp_packet, recv_tcp_packet


class ChatTransport:
    def __init__(
        self,
        my_peer_id: str,
        my_name: str,
        tcp_port: int,
        event_callback: Optional[Callable[[Event], None]] = None,
    ):
        self.my_peer_id = my_peer_id
        self.my_name = my_name
        self.tcp_port = tcp_port
        self.event_callback = event_callback

        self._server_sock: Optional[socket.socket] = None
        self._connections: Dict[str, socket.socket] = {}
        self._send_locks: Dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._running = False

    def start(self) -> None:
        self._running = True
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_sock.bind(("0.0.0.0", self.tcp_port))
        self._server_sock.listen(16)
        self._server_sock.settimeout(1.0)

        threading.Thread(target=self._accept_loop, name="TCP-Acceptor", daemon=True).start()

    def stop(self) -> None:
        self._running = False
        with self._lock:
            peer_ids = list(self._connections.keys())
        for pid in peer_ids:
            self.disconnect_peer(pid, send_bye=True)
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass

    def is_connected(self, peer_id: str) -> bool:
        with self._lock:
            return peer_id in self._connections

    def connect_to_peer(self, peer: Peer) -> bool:
        """Thiết lập kết nối TCP tới peer nếu chưa kết nối."""
        if peer.peer_id == self.my_peer_id:
            return False
        if self.is_connected(peer.peer_id):
            return True
        if peer.status == "offline":
            return False

        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(5.0)
            sock.connect((peer.ip, peer.tcp_port))
            sock.settimeout(None)

            # Gửi gói định danh HELLO ngay sau khi bắt tay TCP
            hello_pkt = encode_tcp_packet(
                "HELLO",
                {"peer_id": self.my_peer_id, "name": self.my_name, "tcp_port": self.tcp_port},
            )
            sock.sendall(hello_pkt)

            peer_info = {
                "peer_id": peer.peer_id,
                "name": peer.name,
                "ip": peer.ip,
                "tcp_port": peer.tcp_port,
            }
            if not self._register_connection(peer.peer_id, sock, is_outgoing=True, peer_info=peer_info):
                return True

            threading.Thread(
                target=self._client_recv_loop,
                args=(sock, peer.peer_id, peer.ip),
                name=f"TCP-Recv-{peer.name}",
                daemon=True,
            ).start()
            return True
        except socket.timeout:
            print(f"[!] Hết thời gian chờ TCP tới {peer.name} ({peer.ip}:{peer.tcp_port})")
        except ConnectionRefusedError:
            print(f"[!] Máy {peer.name} ({peer.ip}:{peer.tcp_port}) từ chối kết nối.")
        except OSError as exc:
            print(f"[!] Lỗi kết nối TCP tới {peer.name} ({peer.ip}:{peer.tcp_port}): {exc}")

        if sock:
            try:
                sock.close()
            except OSError:
                pass
        return False

    def disconnect_peer(
        self,
        peer_id: str,
        send_bye: bool = False,
        expected_sock: Optional[socket.socket] = None,
    ) -> None:
        sock = None
        send_lock = None
        with self._lock:
            current_sock = self._connections.get(peer_id)
            if expected_sock is not None and current_sock is not expected_sock:
                return
            sock = self._connections.pop(peer_id, None)
            send_lock = self._send_locks.pop(peer_id, None)

        if send_bye and sock and send_lock:
            try:
                raw_frame = encode_tcp_packet("BYE", {})
                with send_lock:
                    sock.sendall(raw_frame)
            except Exception:
                pass

        if sock:
            try:
                sock.close()
            except OSError:
                pass
            self._emit(Event("PEER_DISCONNECTED", {"peer_id": peer_id}))

    def send_packet(self, peer_id: str, pkt_type: str, meta: dict, binary_data: bytes = b"") -> bool:
        with self._lock:
            sock = self._connections.get(peer_id)
            send_lock = self._send_locks.get(peer_id)

        if not sock or not send_lock:
            return False

        raw_frame = encode_tcp_packet(pkt_type, meta, binary_data)
        try:
            with send_lock:
                sock.sendall(raw_frame)
            return True
        except OSError:
            self.disconnect_peer(peer_id, send_bye=False)
            return False

    def _register_connection(
        self,
        peer_id: str,
        sock: socket.socket,
        is_outgoing: bool,
        peer_info: Optional[dict] = None,
    ) -> bool:
        with self._lock:
            existing_sock = self._connections.get(peer_id)
            if existing_sock is not None:
                keep_new = (
                    (self.my_peer_id > peer_id)
                    if is_outgoing
                    else (peer_id > self.my_peer_id)
                )
                if not keep_new:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    return False

                try:
                    existing_sock.shutdown(socket.SHUT_RDWR)
                    existing_sock.close()
                except OSError:
                    pass

            self._connections[peer_id] = sock
            self._send_locks[peer_id] = threading.Lock()

        payload = {"peer_id": peer_id}
        if peer_info:
            payload.update(peer_info)
        self._emit(Event("PEER_CONNECTED", payload))
        return True

    def _accept_loop(self) -> None:
        while self._running and self._server_sock:
            try:
                client_sock, addr = self._server_sock.accept()
                client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                client_sock.settimeout(None)
                threading.Thread(
                    target=self._client_recv_loop,
                    args=(client_sock, None, addr[0]),
                    name=f"TCP-Incoming-{addr[0]}",
                    daemon=True,
                ).start()
            except socket.timeout:
                continue
            except OSError:
                break

    def _client_recv_loop(
        self, sock: socket.socket, known_peer_id: Optional[str], remote_ip: str = ""
    ) -> None:
        peer_id = known_peer_id
        try:
            # Nếu là kết nối đến, gói đầu tiên bắt buộc là HELLO
            if peer_id is None:
                pkt_type, meta, _ = recv_tcp_packet(sock)
                if pkt_type != "HELLO" or "peer_id" not in meta:
                    sock.close()
                    return
                peer_id = meta["peer_id"]
                peer_info = {
                    "peer_id": peer_id,
                    "name": meta.get("name", f"Peer-{peer_id[:4]}"),
                    "ip": remote_ip,
                    "tcp_port": int(meta.get("tcp_port", 5001)),
                }
                if not self._register_connection(peer_id, sock, is_outgoing=False, peer_info=peer_info):
                    return

                # Gửi phản hồi HELLO_ACK ngược lại cho bên kết nối tới để đồng bộ 2 chiều
                ack_pkt = encode_tcp_packet(
                    "HELLO_ACK",
                    {
                        "peer_id": self.my_peer_id,
                        "name": self.my_name,
                        "tcp_port": self.tcp_port,
                    },
                )
                with self._lock:
                    send_lock = self._send_locks.get(peer_id)
                if send_lock:
                    with send_lock:
                        sock.sendall(ack_pkt)

            while self._running:
                pkt_type, meta, binary_data = recv_tcp_packet(sock)
                if pkt_type == "BYE":
                    break
                elif pkt_type == "HELLO_ACK":
                    self._emit(
                        Event(
                            "PEER_CONNECTED",
                            {
                                "peer_id": peer_id,
                                "name": meta.get("name", ""),
                                "ip": remote_ip,
                                "tcp_port": int(meta.get("tcp_port", 5001)),
                            },
                        )
                    )
                elif pkt_type == "MSG":
                    self._emit(
                        Event(
                            "MSG_RECEIVED",
                            {
                                "peer_id": peer_id,
                                "ip": remote_ip,
                                "text": binary_data.decode("utf-8", errors="replace"),
                                "msg_id": meta.get("msg_id"),
                            },
                        )
                    )
                elif pkt_type.startswith("FILE_"):
                    self._emit(
                        Event(
                            "FILE_PACKET_RECEIVED",
                            {
                                "peer_id": peer_id,
                                "pkt_type": pkt_type,
                                "meta": meta,
                                "binary_data": binary_data,
                            },
                        )
                    )
        except ConnectionError:
            pass
        except Exception as exc:
            print(f"[!] Lỗi luồng nhận từ peer {peer_id}: {exc}")
        finally:
            if peer_id:
                self.disconnect_peer(peer_id, send_bye=False, expected_sock=sock)
            else:
                try:
                    sock.close()
                except OSError:
                    pass

    def _emit(self, event: Event) -> None:
        if self.event_callback:
            self.event_callback(event)