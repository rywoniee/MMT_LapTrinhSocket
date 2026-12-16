# web_app.py
import json
import os
import queue
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional
from models import Event

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_HTML_PATH = os.path.join(BASE_DIR, "index.html")


class WebAppServer:
    def __init__(
        self,
        host: str,
        port: int,
        api_handlers: Dict[str, Callable[..., Any]],
        html_path: str = DEFAULT_HTML_PATH,
    ):
        self.host = host
        self.port = port
        self.api = api_handlers
        self.html_path = html_path
        self._sse_clients: List[queue.Queue] = []
        self._sse_lock = threading.Lock()
        self._httpd: Optional[ThreadingHTTPServer] = None

    def push_event(self, event: Event) -> None:
        payload = json.dumps(event.to_dict(), ensure_ascii=False, default=str)
        dead_clients: List[queue.Queue] = []
        with self._sse_lock:
            for q in self._sse_clients:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead_clients.append(q)
            for dead in dead_clients:
                self._sse_clients.remove(dead)

    def start(self) -> None:
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # Tắt log HTTP mặc định để console gọn gàng

            def _send_json(self, data: Any, status: int = 200) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _serve_html(self) -> None:
                try:
                    with open(server_ref.html_path, "rb") as f:
                        body = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except FileNotFoundError:
                    self.send_error(404, f"Không tìm thấy tệp giao diện: {server_ref.html_path}")

            def do_GET(self) -> None:
                if self.path in ("/", "/index.html"):
                    self._serve_html()

                elif self.path == "/api/state":
                    self._send_json(server_ref.api["get_state"]())

                elif self.path == "/api/events":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    q: queue.Queue = queue.Queue(maxsize=100)
                    with server_ref._sse_lock:
                        server_ref._sse_clients.append(q)
                    try:
                        while True:
                            try:
                                msg = q.get(timeout=15.0)
                                self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with server_ref._sse_lock:
                            if q in server_ref._sse_clients:
                                server_ref._sse_clients.remove(q)

                else:
                    self.send_error(404)

            def do_POST(self) -> None:
                # Nhánh gửi tệp tin (nhận dữ liệu nhị phân thô)
                if self.path == "/api/file/send":
                    peer_id = self.headers.get("X-Peer-Id", "")
                    raw_name = urllib.parse.unquote(self.headers.get("X-Filename", "upload.bin"))
                    safe_name = os.path.basename(raw_name) or "upload.bin"
                    content_len = int(self.headers.get("Content-Length", "0"))

                    tmp_dir = tempfile.mkdtemp(prefix="p2p_upload_")
                    tmp_path = os.path.join(tmp_dir, safe_name)
                    remaining = content_len
                    with open(tmp_path, "wb") as f:
                        while remaining > 0:
                            chunk = self.rfile.read(min(65536, remaining))
                            if not chunk:
                                break
                            f.write(chunk)
                            remaining -= len(chunk)

                    res = server_ref.api["send_file"](peer_id, tmp_path)
                    self._send_json(res)
                    return

                # 2. Các nhánh API còn lại (nhận dữ liệu JSON - bọc try...except ở đây)
                content_len = int(self.headers.get("Content-Length", "0"))
                body_bytes = self.rfile.read(content_len) if content_len > 0 else b"{}"
                try:
                    payload = json.loads(body_bytes.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json({"ok": False, "error": "Dữ liệu JSON không hợp lệ."}, status=400)
                    return

                if self.path == "/api/peers/refresh":
                    self._send_json(server_ref.api["refresh_peers"]())

                elif self.path == "/api/chat/select":
                    self._send_json(server_ref.api["select_peer"](payload.get("peer_id", "")))

                elif self.path == "/api/chat/send":
                    self._send_json(
                        server_ref.api["send_message"](payload.get("peer_id", ""), payload.get("text", ""))
                    )

                elif self.path == "/api/status":
                    self._send_json(server_ref.api["set_status"](payload.get("status", "online")))

                elif self.path == "/api/chat/leave":
                    self._send_json(server_ref.api["leave_chat"](payload.get("peer_id", "")))

                else:
                    self.send_error(404)

        class QuietThreadingHTTPServer(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                # Bỏ qua các lỗi ngắt kết nối bình thường từ trình duyệt (F5, đóng tab)
                import sys
                exc_type = sys.exc_info()[0]
                if exc_type in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    return
                super().handle_error(request, client_address)

        self._httpd = QuietThreadingHTTPServer((self.host, self.port), Handler)
        threading.Thread(target=self._httpd.serve_forever, name="WebApp-Server", daemon=True).start()