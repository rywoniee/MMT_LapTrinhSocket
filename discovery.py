# discovery.py
import socket
import threading
import time

from typing import Callable, Dict, List, Optional
from models import Event, Peer
from protocol import decode_udp_presence, encode_udp_presence


class DiscoveryService:
    def __init__(
        self,
        my_peer_id: str,
        my_name: str,
        my_tcp_port: int,
        udp_port: int = 9999,
        event_callback: Optional[Callable[[Event], None]] = None,
    ):
        self.my_peer_id = my_peer_id
        self.my_name = my_name
        self.my_tcp_port = my_tcp_port
        self.udp_port = udp_port
        self.status = "online"
        self.event_callback = event_callback

        self._peers: Dict[str, Peer] = {}
        self._lock = threading.Lock()
        self._running = False
        self._sock: Optional[socket.socket] = None

    def start(self) -> None:
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1) # pyright: ignore[reportAttributeAccessIssue]
            except OSError:
                pass
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self._sock.bind(("", self.udp_port))
        self._sock.settimeout(1.0)

        threading.Thread(target=self._broadcast_loop, name="UDP-Broadcaster", daemon=True).start()
        threading.Thread(target=self._listen_loop, name="UDP-Listener", daemon=True).start()
        threading.Thread(target=self._timeout_loop, name="UDP-TimeoutChecker", daemon=True).start()

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    def set_status(self, new_status: str) -> None:
        if new_status in ("online", "away"):
            self.status = new_status
            self.broadcast_now()

    def broadcast_now(self) -> None:
        if not self._sock:
            return
        packet = encode_udp_presence(self.my_peer_id, self.my_name, self.my_tcp_port, self.status)
        for target_ip in ("255.255.255.255", "127.255.255.255", "127.0.0.1"):
            try:
                self._sock.sendto(packet, (target_ip, self.udp_port))
            except OSError:
                pass

    def get_peers(self) -> List[Peer]:
        with self._lock:
            return list(self._peers.values())

    def get_peer(self, peer_id: str) -> Optional[Peer]:
        with self._lock:
            return self._peers.get(peer_id)

    def upsert_peer(self, peer_id: str, name: str, ip: str, tcp_port: int) -> None:
        """Thêm mới hoặc cập nhật thông tin peer từ gói TCP HELLO nếu UDP chưa kịp nhận."""
        now = time.time()
        emit_event: Optional[Event] = None
        with self._lock:
            existing = self._peers.get(peer_id)
            if existing is None:
                peer = Peer(
                    peer_id=peer_id,
                    name=name or f"Peer-{peer_id}",
                    ip=ip,
                    tcp_port=tcp_port,
                    status="online",
                    last_seen=now,
                )
                self._peers[peer_id] = peer
                emit_event = Event("PEER_ONLINE", {"peer": peer.to_dict()})
            else:
                was_offline = existing.status == "offline"
                if name:
                    existing.name = name
                if ip:
                    existing.ip = ip
                if tcp_port:
                    existing.tcp_port = tcp_port
                existing.status = "online"
                existing.last_seen = now
                if was_offline:
                    emit_event = Event("PEER_ONLINE", {"peer": existing.to_dict()})
        if emit_event:
            self._emit(emit_event)

    def mark_peer_connected(self, peer_id: str, is_connected: bool) -> None:
        with self._lock:
            if peer_id in self._peers:
                self._peers[peer_id].connected = is_connected

    def increment_unread(self, peer_id: str) -> int:
        with self._lock:
            if peer_id in self._peers:
                self._peers[peer_id].unread_count += 1
                return self._peers[peer_id].unread_count
            return 0

    def reset_unread(self, peer_id: str) -> None:
        with self._lock:
            if peer_id in self._peers:
                self._peers[peer_id].unread_count = 0

    def _emit(self, event: Event) -> None:
        if self.event_callback:
            self.event_callback(event)

    def _broadcast_loop(self) -> None:
        while self._running:
            self.broadcast_now()
            time.sleep(3.0)

    def _listen_loop(self) -> None:
        while self._running and self._sock:
            try:
                data, addr = self._sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break

            parsed = decode_udp_presence(data)
            if not parsed or parsed["peer_id"] == self.my_peer_id:
                continue

            sender_ip = addr[0]
            pid = parsed["peer_id"]
            now = time.time()
            emit_event: Optional[Event] = None

            with self._lock:
                existing = self._peers.get(pid)
                if existing is None:
                    peer = Peer(
                        peer_id=pid,
                        name=parsed["name"],
                        ip=sender_ip,
                        tcp_port=parsed["tcp_port"],
                        status=parsed["status"],
                        last_seen=now,
                    )
                    self._peers[pid] = peer
                    emit_event = Event("PEER_ONLINE", {"peer": peer.to_dict()})
                else:
                    was_offline = existing.status == "offline"
                    status_changed = existing.status != parsed["status"] or existing.ip != sender_ip
                    existing.name = parsed["name"]
                    existing.ip = sender_ip
                    existing.tcp_port = parsed["tcp_port"]
                    existing.status = parsed["status"]
                    existing.last_seen = now
                    if was_offline:
                        emit_event = Event("PEER_ONLINE", {"peer": existing.to_dict()})
                    elif status_changed:
                        emit_event = Event("PEER_UPDATED", {"peer": existing.to_dict()})

            if emit_event:
                self._emit(emit_event)

    def _timeout_loop(self) -> None:
        while self._running:
            time.sleep(1.0)
            now = time.time()
            offline_events: List[Event] = []
            with self._lock:
                for peer in self._peers.values():
                    if peer.status != "offline" and (now - peer.last_seen) > 10.0:
                        peer.status = "offline"
                        peer.connected = False
                        offline_events.append(Event("PEER_OFFLINE", {"peer": peer.to_dict()}))
            for ev in offline_events:
                self._emit(ev)