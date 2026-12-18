import errno
import logging
import socket
import threading
import time

from copy import copy
from typing import Callable, Dict, List, Optional
from core.models import Event, Peer
from core.protocol import decode_udp_presence, encode_udp_presence


logger = logging.getLogger(__name__)
BROADCAST_INTERVAL = 3.0
EXPIRY_CHECK_INTERVAL = 1.0


class DiscoveryService:
    def __init__(
        self,
        my_peer_id: str,
        my_name: str,
        my_tcp_port: int,
        udp_port: int = 9999,
        event_callback: Optional[Callable[[Event], None]] = None,
        peer_timeout: float = 10.0,
        bcast: str = "255.255.255.255",
    ):
        self.my_peer_id = my_peer_id
        self.my_name = my_name
        self.my_tcp_port = my_tcp_port
        self.udp_port = udp_port
        self.bcast = bcast
        self.status = "online"
        self.event_callback = event_callback
        self.peer_timeout = peer_timeout

        self._peers: Dict[str, Peer] = {}
        self._tcp_only_peers: set[str] = set()
        self._undiscovered_unread: Dict[str, int] = {}
        self._lock = threading.Lock()
        # Keep transition notifications ordered without holding the peer lock in callbacks.
        self._transition_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._stop_event.set()
        self._sock: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._last_send_error: Optional[str] = None
        self._threads: List[threading.Thread] = []

    def start(self) -> None:
        operation = "create socket"
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            operation = "set SO_REUSEADDR"
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError as exc:
                    logger.warning("UDP set SO_REUSEPORT for 0.0.0.0:%s failed: %s", self.udp_port, exc)
            operation = "set SO_BROADCAST"
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            operation = "bind"
            self._sock.bind(("", self.udp_port))
            operation = "set receive timeout"
            self._sock.settimeout(1.0)
        except OSError as exc:
            logger.error("UDP startup %s for 0.0.0.0:%s failed: %s", operation, self.udp_port, exc)
            self.stop()
            raise

        self._stop_event.clear()
        for target, name in ((self._broadcast_loop, "UDP-Broadcaster"),
                             (self._listen_loop, "UDP-Listener"),
                             (self._timeout_loop, "UDP-TimeoutChecker")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock:
            try:
                sock.close()
            except OSError as exc:
                logger.warning("UDP close for 0.0.0.0:%s failed: %s", self.udp_port, exc)
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join()
        self._threads.clear()

    def set_status(self, new_status: str) -> None:
        if new_status in ("online", "away"):
            self.status = new_status
            self.broadcast_now()

    def broadcast_now(self) -> None:
        with self._send_lock:
            sock = self._sock
            if not sock:
                return
            packet = encode_udp_presence(self.my_peer_id, self.my_name, self.my_tcp_port, self.status)
            try:
                sock.sendto(packet, (self.bcast, self.udp_port))
            except OSError as exc:
                if self._sock is not sock:
                    return
                error = str(exc)
                if error != self._last_send_error:
                    logger.warning("UDP send to %s:%s failed: %s", self.bcast, self.udp_port, exc)
                    self._last_send_error = error
            else:
                self._last_send_error = None

    def upsert_peer_from_tcp(
        self,
        peer_id: str,
        *,
        name: str = "",
        ip: str = "",
        tcp_port: Optional[int] = None,
    ) -> None:
        """Register peers learned from the TCP handshake when UDP discovery is unavailable."""
        emit_event: Optional[Event] = None
        with self._transition_lock:
            with self._lock:
                peer = self._peers.get(peer_id)
                if peer is None:
                    peer = Peer(
                        peer_id=peer_id, name=name or f"Peer-{peer_id[:4]}", ip=ip,
                        tcp_port=tcp_port or 5001, last_seen=time.monotonic(), connected=True,
                        unread_count=self._undiscovered_unread.pop(peer_id, 0),
                    )
                    self._peers[peer_id] = peer
                    self._tcp_only_peers.add(peer_id)
                    emit_event = Event("PEER_ONLINE", {"peer": peer.to_dict()})
                else:
                    original = (peer.name, peer.ip, peer.tcp_port, peer.connected)
                    peer.name = name or peer.name
                    peer.ip = ip or peer.ip
                    peer.tcp_port = tcp_port or peer.tcp_port
                    peer.connected = True
                    if peer.status == "offline":
                        peer.status = "online"
                        peer.last_seen = time.monotonic()
                        self._tcp_only_peers.add(peer_id)
                        emit_event = Event("PEER_ONLINE", {"peer": peer.to_dict()})
                    elif original != (peer.name, peer.ip, peer.tcp_port, peer.connected):
                        emit_event = Event("PEER_UPDATED", {"peer": peer.to_dict()})
            if emit_event:
                self._emit(emit_event)

    def get_peers(self) -> List[Peer]:
        with self._lock:
            return [copy(peer) for peer in self._peers.values() if peer.status != "offline"]

    def get_peer(self, peer_id: str) -> Optional[Peer]:
        with self._lock:
            return copy(self._peers.get(peer_id))

    def mark_peer_connected(self, peer_id: str, is_connected: bool) -> None:
        with self._lock:
            peer = self._peers.get(peer_id)
            if peer is not None:
                if not is_connected and peer.connected and peer_id in self._tcp_only_peers:
                    peer.last_seen = time.monotonic()
                peer.connected = is_connected

    def increment_unread(self, peer_id: str) -> int:
        with self._lock:
            if peer_id in self._peers:
                self._peers[peer_id].unread_count += 1
                return self._peers[peer_id].unread_count
            count = self._undiscovered_unread.get(peer_id, 0) + 1
            self._undiscovered_unread[peer_id] = count
            return count

    def reset_unread(self, peer_id: str) -> None:
        with self._lock:
            if peer_id in self._peers:
                self._peers[peer_id].unread_count = 0
            self._undiscovered_unread.pop(peer_id, None)

    def _emit(self, event: Event) -> None:
        if self.event_callback:
            self.event_callback(event)

    def _broadcast_loop(self) -> None:
        while not self._stop_event.is_set():
            self.broadcast_now()
            if self._stop_event.wait(BROADCAST_INTERVAL):
                break

    def _listen_loop(self) -> None:
        sock = self._sock
        while sock and not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError as exc:
                # Windows reports an oversized datagram instead of returning truncated data.
                if exc.errno == errno.EMSGSIZE or getattr(exc, "winerror", None) == 10040:
                    continue
                if not self._stop_event.is_set():
                    logger.error("UDP receive on 0.0.0.0:%s failed: %s", self.udp_port, exc)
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
                self._tcp_only_peers.discard(pid)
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
                        unread_count=self._undiscovered_unread.pop(pid, 0),
                    )
                    self._peers[pid] = peer
                    emit_event = Event("PEER_ONLINE", {"peer": peer.to_dict()})
                else:
                    was_offline = existing.status == "offline"
                    details_changed = (
                        existing.name != parsed["name"]
                        or existing.ip != sender_ip
                        or existing.tcp_port != parsed["tcp_port"]
                        or existing.status != parsed["status"]
                    )
                    existing.last_seen = now
                    if details_changed:
                        existing.name = parsed["name"]
                        existing.ip = sender_ip
                        existing.tcp_port = parsed["tcp_port"]
                        existing.status = parsed["status"]
                        event_type = "PEER_ONLINE" if was_offline else "PEER_UPDATED"
                        emit_event = Event(event_type, {"peer": existing.to_dict()})

            if emit_event:
                self._emit(emit_event)

    def _timeout_loop(self) -> None:
        while not self._stop_event.wait(EXPIRY_CHECK_INTERVAL):
            self._expire_peers()

    def _expire_peers(self) -> None:
        offline_events: List[Event] = []
        with self._transition_lock:
            with self._lock:
                now = time.monotonic()
                for peer in self._peers.values():
                    if peer.connected and peer.peer_id in self._tcp_only_peers:
                        continue
                    if peer.status != "offline" and (now - peer.last_seen) >= self.peer_timeout:
                        peer.status = "offline"
                        peer.connected = False
                        self._tcp_only_peers.discard(peer.peer_id)
                        offline_events.append(Event("PEER_OFFLINE", {"peer": peer.to_dict()}))
            for ev in offline_events:
                self._emit(ev)
