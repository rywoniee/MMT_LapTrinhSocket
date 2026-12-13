# protocol.py
import json
import socket
from typing import Any, Dict, Optional, Tuple


class ProtocolError(Exception):
    pass


# --- GIAO THỨC UDP DISCOVERY ---
def encode_udp_presence(peer_id: str, name: str, tcp_port: int, status: str) -> bytes:
    # Định dạng mở rộng từ mẫu đề bài: HELLO|<peer_id>|<name>|<tcp_port>|<status>
    safe_name = name.replace("|", "_").strip()
    msg = f"HELLO|{peer_id}|{safe_name}|{tcp_port}|{status}"
    return msg.encode("utf-8")


def decode_udp_presence(data: bytes) -> Optional[Dict[str, Any]]:
    try:
        text = data.decode("utf-8")
        parts = text.split("|")
        if len(parts) != 5 or parts[0] != "HELLO":
            return None
        if not parts[1].strip() or not parts[2].strip():
            return None
        tcp_port = int(parts[3])
        if not 1 <= tcp_port <= 65535:
            return None
        if parts[4] not in ("online", "away"):
            return None
        return {
            "peer_id": parts[1],
            "name": parts[2],
            "tcp_port": tcp_port,
            "status": parts[4],
        }
    except Exception:
        return None


# --- GIAO THỨC TCP FRAMING ---
# Cấu trúc frame: <TYPE>|<JSON_META>|<BIN_LEN>\n<BIN_DATA>
VALID_TYPES = {"HELLO", "MSG", "FILE_START", "FILE_CHUNK", "FILE_END", "FILE_CANCEL", "BYE"}
MAX_HEADER_SIZE = 8192
MAX_BINARY_SIZE = 10 * 1024 * 1024  # Giới hạn an toàn 10MB/frame


def encode_tcp_packet(pkt_type: str, meta: Optional[Dict[str, Any]] = None, binary_data: bytes = b"") -> bytes:
    if pkt_type not in VALID_TYPES:
        raise ProtocolError(f"Loại gói tin không hợp lệ: {pkt_type}")
    meta_json = json.dumps(meta or {}, ensure_ascii=False, separators=(",", ":"))
    header = f"{pkt_type}|{meta_json}|{len(binary_data)}\n".encode("utf-8")
    return header + binary_data


def recv_exact(sock: socket.socket, num_bytes: int) -> bytes:
    """Đọc chính xác num_bytes từ TCP stream, xử lý phân mảnh gói tin."""
    chunks = bytearray()
    while len(chunks) < num_bytes:
        chunk = sock.recv(num_bytes - len(chunks))
        if not chunk:
            raise ConnectionError("Kết nối TCP đã bị đóng bởi đối tác.")
        chunks.extend(chunk)
    return bytes(chunks)


def recv_tcp_packet(sock: socket.socket) -> Tuple[str, Dict[str, Any], bytes]:
    """Đọc 1 frame hoàn chỉnh từ socket TCP."""
    header_bytes = bytearray()
    while True:
        ch = sock.recv(1)
        if not ch:
            if not header_bytes:
                raise ConnectionError("Đối tác ngắt kết nối.")
            raise ProtocolError("Header TCP bị cắt ngang đột ngột.")
        if ch == b"\n":
            break
        header_bytes.extend(ch)
        if len(header_bytes) > MAX_HEADER_SIZE:
            raise ProtocolError("Header vượt quá kích thước cho phép.")

    try:
        header_str = header_bytes.decode("utf-8")
        pkt_type, meta_str, bin_len_str = header_str.split("|", 2)
        if pkt_type not in VALID_TYPES:
            raise ProtocolError(f"Packet type không xác định: {pkt_type}")
        meta = json.loads(meta_str)
        bin_len = int(bin_len_str)
        if bin_len < 0 or bin_len > MAX_BINARY_SIZE:
            raise ProtocolError(f"Kích thước payload bất thường: {bin_len}")
    except ProtocolError:
        raise
    except Exception as exc:
        raise ProtocolError(f"Lỗi giải mã header TCP: {exc}") from exc

    binary_data = recv_exact(sock, bin_len) if bin_len > 0 else b""
    return pkt_type, meta, binary_data