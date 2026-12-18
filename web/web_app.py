import json
import os
import queue
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional
from core.models import Event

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
        self._server_thread: Optional[threading.Thread] = None
        self._running = False

    def push_event(self, event: Event) -> None:
        payload = json.dumps(event.to_dict(), ensure_ascii=False, default=str)
        with self._sse_lock:
            for client in self._sse_clients[:]:
                try:
                    client.put_nowait(payload)
                except queue.Full:
                    self._finish_stream(client)
                    self._sse_clients.remove(client)

    @staticmethod
    def _finish_stream(client: queue.Queue) -> None:
        try:
            client.put_nowait(None)
        except queue.Full:
            try:
                client.get_nowait()
            except queue.Empty:
                pass
            client.put_nowait(None)

    def start(self) -> None:
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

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
                        while server_ref._running:
                            try:
                                msg = q.get(timeout=15.0)
                                if msg is None:
                                    break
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
                if self.path == "/api/file/send":
                    peer_id = self.headers.get("X-Peer-Id", "")
                    raw_name = urllib.parse.unquote(self.headers.get("X-Filename", "upload.bin"))
                    safe_name = os.path.basename(raw_name) or "upload.bin"
                    content_len = int(self.headers.get("Content-Length", "0"))

                    tmp_dir = tempfile.mkdtemp(prefix="p2p_upload_")
                    tmp_path = os.path.join(tmp_dir, safe_name)
                    res = {"ok": False}
                    try:
                        remaining = content_len
                        with open(tmp_path, "wb") as f:
                            while remaining > 0:
                                chunk = self.rfile.read(min(65536, remaining))
                                if not chunk:
                                    raise OSError("Upload ended before all bytes were received.")
                                f.write(chunk)
                                remaining -= len(chunk)
                        res = server_ref.api["send_file"](peer_id, tmp_path, cleanup_after=True)
                    except Exception as exc:
                        res = {"ok": False, "error": str(exc)}
                    finally:
                        if not res.get("ok"):
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass
                            try:
                                os.rmdir(tmp_dir)
                            except OSError:
                                pass
                    self._send_json(res)
                    return

                content_len = int(self.headers.get("Content-Length", "0"))
                body_bytes = self.rfile.read(content_len) if content_len > 0 else b"{}"
                payload = json.loads(body_bytes.decode("utf-8"))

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

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._running = True
        self._server_thread = threading.Thread(target=self._httpd.serve_forever, name="WebApp-Server", daemon=True)
        self._server_thread.start()

    def stop(self) -> None:
        self._running = False
        if self._httpd:
            if self._server_thread and self._server_thread.ident is not None:
                self._httpd.shutdown()
            with self._sse_lock:
                for client in self._sse_clients:
                    self._finish_stream(client)
            self._httpd.server_close()
            self._httpd = None
        if self._server_thread:
            if self._server_thread.ident is not None:
                self._server_thread.join()
            self._server_thread = None
