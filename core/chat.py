import socket
import threading
from typing import Callable, Dict, Optional
from core.models import Event, Peer
from core.protocol import ProtocolError, encode_tcp_packet, recv_tcp_packet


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
        self._sockets = set()
        self._workers = []
        self._accept_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._running = True
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server_sock.bind(("0.0.0.0", self.tcp_port))
        self.tcp_port = self._server_sock.getsockname()[1]
        self._server_sock.listen(16)
        self._server_sock.settimeout(1.0)

        self._accept_thread = threading.Thread(target=self._accept_loop, name="TCP-Acceptor", daemon=True)
        self._accept_thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            peer_ids = list(self._connections.keys())
            sockets = list(self._sockets)
            workers = list(self._workers)
            connections = [(sock, self._send_locks[pid]) for pid, sock in self._connections.items()]
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass
        # BYE is best effort: a busy sender must not prevent shutdown.
        for sock, send_lock in connections:
            if send_lock.acquire(blocking=False):
                try:
                    sock.settimeout(0.2)
                    sock.sendall(encode_tcp_packet("BYE", {}))
                except OSError:
                    pass
                finally:
                    send_lock.release()
        # Unblock both receivers and senders before waiting for workers.
        for sock in sockets:
            self._close_socket(sock)
        for pid in peer_ids:
            self.disconnect_peer(pid)
        if self._accept_thread:
            if self._accept_thread.ident is not None:
                self._accept_thread.join()
            self._accept_thread = None
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join()
        with self._lock:
            self._workers.clear()
            self._sockets.clear()
        self._server_sock = None

    @staticmethod
    def _close_socket(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _track_socket(self, sock: socket.socket) -> bool:
        with self._lock:
            if self._running:
                self._sockets.add(sock)
                return True
        self._close_socket(sock)
        return False

    def _start_receiver(self, sock: socket.socket, peer_id: Optional[str], name: str, remote_ip: str = "") -> None:
        with self._lock:
            if not self._running:
                return
            worker = threading.Thread(target=self._client_recv_loop, args=(sock, peer_id, remote_ip), name=name, daemon=True)
            worker.start()
            self._workers.append(worker)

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

        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if not self._track_socket(sock):
                return False
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(5.0)
            sock.connect((peer.ip, peer.tcp_port))
            sock.settimeout(None)

            hello_pkt = encode_tcp_packet(
                "HELLO",
                {"peer_id": self.my_peer_id, "name": self.my_name, "tcp_port": self.tcp_port},
            )
            sock.sendall(hello_pkt)

            if not self._register_connection(peer.peer_id, sock, is_outgoing=True):
                self._close_socket(sock)
                with self._lock:
                    self._sockets.discard(sock)
                return self.is_connected(peer.peer_id)
            self._start_receiver(sock, peer.peer_id, f"TCP-Recv-{peer.name}", peer.ip)
            return True
        except OSError:
            if sock:
                self._close_socket(sock)
            with self._lock:
                self._sockets.discard(sock)
            return False

    def disconnect_peer(self, peer_id: str, send_bye: bool = False, expected_socket: Optional[socket.socket] = None) -> None:
        if send_bye:
            try:
                self.send_packet(peer_id, "BYE", {})
            except Exception:
                pass

        sock = None
        with self._lock:
            if expected_socket is not None and self._connections.get(peer_id) is not expected_socket:
                return
            sock = self._connections.pop(peer_id, None)
            self._send_locks.pop(peer_id, None)

        if sock:
            self._close_socket(sock)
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
            self.disconnect_peer(peer_id, send_bye=False, expected_socket=sock)
            return False

    def _register_connection(
        self, peer_id: str, sock: socket.socket, *, is_outgoing: bool, peer_info: Optional[dict] = None
    ) -> bool:
        with self._lock:
            if not self._running:
                return False
            old_sock = self._connections.get(peer_id)
            # Both peers prefer the connection initiated by the higher peer ID.
            if old_sock is not None and is_outgoing != (self.my_peer_id > peer_id):
                return False
            self._connections[peer_id] = sock
            self._send_locks[peer_id] = threading.Lock()

        if old_sock:
            self._close_socket(old_sock)

        self._emit(Event("PEER_CONNECTED", {"peer_id": peer_id, **(peer_info or {})}))
        return True

    def _accept_loop(self) -> None:
        while self._running and self._server_sock:
            try:
                client_sock, addr = self._server_sock.accept()
                if not self._track_socket(client_sock):
                    break
                client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                client_sock.settimeout(None)
                self._start_receiver(client_sock, None, f"TCP-Incoming-{addr[0]}", addr[0])
            except socket.timeout:
                continue
            except OSError:
                break

    def _client_recv_loop(
        self, sock: socket.socket, known_peer_id: Optional[str], remote_ip: str = ""
    ) -> None:
        peer_id = known_peer_id
        try:
            if peer_id is None:
                pkt_type, meta, _ = recv_tcp_packet(sock)
                if pkt_type != "HELLO" or not isinstance(meta, dict):
                    return
                incoming_id = meta.get("peer_id")
                if not isinstance(incoming_id, str) or not incoming_id.strip() or incoming_id == self.my_peer_id:
                    return
                peer_id = incoming_id
                if not self._register_connection(
                    peer_id, sock, is_outgoing=False, peer_info=self._peer_details(meta, remote_ip)
                ):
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
                    send_lock = self._send_locks.get(peer_id) if self._connections.get(peer_id) is sock else None
                if send_lock:
                    with send_lock:
                        sock.sendall(ack_pkt)

            while self._running:
                pkt_type, meta, binary_data = recv_tcp_packet(sock)
                if pkt_type == "BYE":
                    break
                elif pkt_type == "HELLO_ACK":
                    if known_peer_id and isinstance(meta, dict) and meta.get("peer_id") == known_peer_id:
                        self._emit(Event("PEER_IDENTIFIED", {"peer_id": peer_id, **self._peer_details(meta, remote_ip)}))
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
        except (ConnectionError, ProtocolError, OSError):
            pass
        finally:
            if peer_id:
                self.disconnect_peer(peer_id, send_bye=False, expected_socket=sock)
            self._close_socket(sock)
            with self._lock:
                self._sockets.discard(sock)
                current = threading.current_thread()
                if current in self._workers:
                    self._workers.remove(current)

    @staticmethod
    def _peer_details(meta: dict, remote_ip: str) -> dict:
        details = {"ip": remote_ip}
        name = meta.get("name")
        if isinstance(name, str) and name.strip():
            details["name"] = name.strip()
        tcp_port = meta.get("tcp_port")
        if type(tcp_port) is int and 1 <= tcp_port <= 65535:
            details["tcp_port"] = tcp_port
        return details

    def _emit(self, event: Event) -> None:
        if self.event_callback:
            self.event_callback(event)
