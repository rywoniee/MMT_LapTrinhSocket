# discovery.py
import socket
import threading
import time

from copy import deepcopy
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
        peer_timeout: float = 10.0,
    ):
        self.my_peer_id = my_peer_id
        self.my_name = my_name
        self.my_tcp_port = my_tcp_port
        self.udp_port = udp_port
        self.status = "online"
        self.event_callback = event_callback
        self.peer_timeout = peer_timeout

        self._peers: Dict[str, Peer] = {}
        self._lock = threading.Lock()
        # Keep transition notifications ordered without holding the peer lock in callbacks.
        self._transition_lock = threading.RLock()
        self._running = False
        self._sock: Optional[socket.socket] = None

    def start(self) -> None:
        self._running = True
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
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
        # Gửi tới cả mạng LAN broadcast và loopback broadcast (hỗ trợ test offline 1 máy)
        for target_ip in ("255.255.255.255", "127.255.255.255"):
            try:
                self._sock.sendto(packet, (target_ip, self.udp_port))
            except OSError:
                pass

    def get_peers(self) -> List[Peer]:
        with self._lock:
            return [deepcopy(peer) for peer in self._peers.values() if peer.status != "offline"]

    def get_peer(self, peer_id: str) -> Optional[Peer]:
        with self._lock:
            return deepcopy(self._peers.get(peer_id))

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

            self._handle_presence(data, addr[0])

    def _handle_presence(self, data: bytes, sender_ip: str) -> None:
        parsed = decode_udp_presence(data)
        if not parsed or parsed["peer_id"] == self.my_peer_id:
            return

        pid = parsed["peer_id"]
        emit_event: Optional[Event] = None
        with self._transition_lock:
            with self._lock:
                now = time.monotonic()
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
            self._expire_peers()

    def _expire_peers(self) -> None:
        offline_events: List[Event] = []
        with self._transition_lock:
            with self._lock:
                now = time.monotonic()
                for peer in self._peers.values():
                    if peer.status != "offline" and (now - peer.last_seen) >= self.peer_timeout:
                        peer.status = "offline"
                        peer.connected = False
                        offline_events.append(Event("PEER_OFFLINE", {"peer": peer.to_dict()}))
            for ev in offline_events:
                self._emit(ev)
