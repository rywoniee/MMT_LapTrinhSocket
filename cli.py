import threading

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout

from models import Event


class TerminalUI:
    def __init__(self, app):
        self.app = app
        self._output_lock = threading.Lock()

    def run(self) -> None:
        with patch_stdout():
            try:
                self.app.set_event_handler(self.handle_event)
                session = PromptSession()
                self.show_message(
                    "====================================\n"
                    "        LAN CHAT & FILE SHARING\n"
                    "====================================\n"
                    f"[*] Username: {self.app.name}\n"
                    f"[*] TCP port: {self.app.tcp_port}\n"
                    f"[*] UDP port: {self.app.udp_port}\n"
                    "[*] Type /help to see commands."
                )
                self.app.start()
                while self.handle_command(session.prompt("> ")):
                    pass
            except (KeyboardInterrupt, EOFError):
                pass
            finally:
                try:
                    self.app.stop()
                finally:
                    self.app.set_event_handler(None)
            self.show_message("[*] Goodbye!")

    def handle_command(self, text: str) -> bool:
        command = text.strip()
        if not command:
            return True
        if command == "/quit":
            return False
        if command == "/help":
            self.show_help()
        elif command.startswith("/"):
            self.show_message(f"Unknown command: {command}. Type /help to see commands.")
        else:
            self.show_message("Sending text is not supported in the terminal yet. Type /help to see commands.")
        return True

    def handle_event(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        peer = payload.get("peer")
        peer = peer if isinstance(peer, dict) else {}
        name = peer.get("name") or peer.get("peer_id") or payload.get("peer_id") or "Unknown peer"
        if event.type in ("PEER_ONLINE", "PEER_OFFLINE", "PEER_UPDATED"):
            action = {"PEER_ONLINE": "is online", "PEER_OFFLINE": "is offline", "PEER_UPDATED": "updated their details"}[event.type]
            self.show_message(f"[*] {name} {action} (status: {peer.get('status') or 'unknown'}).")
        elif event.type in ("PEER_CONNECTED", "PEER_DISCONNECTED"):
            action = "connected" if event.type == "PEER_CONNECTED" else "disconnected"
            self.show_message(f"[*] {name} {action}.")
        elif event.type == "MSG_RECEIVED":
            self.show_message(f"[{name}] {payload.get('text') or ''}")
        elif event.type == "MSG_SENT":
            self.show_message(f"[*] Message sent to {name}.")
        elif event.type == "CHAT_SELECTED":
            self.show_message(f"[*] Selected {name}.")
        elif event.type == "STATUS_CHANGED":
            self.show_message(f"[*] Status: {payload.get('status') or 'unknown'}.")
        elif event.type == "FILE_ERROR":
            self.show_message(f"[File error] {payload.get('message') or 'Unknown file error'}")
        elif event.type in ("FILE_PACKET_RECEIVED", "FILE_PROGRESS"):
            # Packet data and progress remain in the application, not the terminal UI.
            return
        else:
            self.show_message(f"[*] Event: {event.type or 'unknown'}")

    def show_message(self, message: str) -> None:
        with self._output_lock:
            print(message, flush=True)

    def show_help(self) -> None:
        self.show_message(
            "Commands:\n"
            "  /help  Show this help.\n"
            "  /quit  Shut down and exit.\n"
            "Ctrl+C or EOF also exits."
        )
