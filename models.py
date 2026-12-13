# models.py
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Optional
import time


@dataclass
class Peer:
    peer_id: str
    name: str
    ip: str
    tcp_port: int
    status: str = "online"          # "online" | "away" | "offline"
    last_seen: float = field(default_factory=time.monotonic)
    connected: bool = False
    unread_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "peer_id": self.peer_id,
            "name": self.name,
            "ip": self.ip,
            "tcp_port": self.tcp_port,
            "status": self.status,
            "last_seen": self.last_seen,
            "connected": self.connected,
            "unread_count": self.unread_count,
        }


@dataclass
class Event:
    type: str                       # VD: PEER_ONLINE, PEER_OFFLINE, MSG_RECEIVED, FILE_PROGRESS...
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
