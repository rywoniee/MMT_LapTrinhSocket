import threading

from prompt_toolkit import PromptSession
from prompt_toolkit.patch_stdout import patch_stdout

from models import Event


class TerminalUI:
    def __init__(self, app):
        self.app = app
        self._output_lock = threading.Lock()
        self.listed_peer_ids = {}
        self._has_listed_peers = False
        self._peer_statuses = {}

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
        parts = command.split()
        if parts[0] == "/help":
            if len(parts) != 1:
                self.show_message("Usage: /help")
            else:
                self.show_help()
        elif parts[0] == "/list":
            if len(parts) != 1:
                self.show_message("Usage: /list")
            else:
                self.show_peers()
        elif parts[0] == "/chat":
            if len(parts) == 1:
                self.show_message("Usage: /chat <name|number>")
            else:
                self.select_chat(command.split(maxsplit=1)[1])
        elif parts[0] == "/leave":
            if len(parts) != 1:
                self.show_message("Usage: /leave")
            else:
                peer_id = self.app.active_peer_id
                if not peer_id:
                    self.show_message("No conversation is active. Use /chat <name|number> to select a peer.")
                else:
                    try:
                        result = self.app.leave_chat(peer_id)
                        if not result["ok"]:
                            self.show_message(f"[Error] {result.get('error') or 'Could not leave conversation.'}")
                    except Exception as exc:
                        self.show_message(f"[Error] Could not leave conversation: {exc}")
        elif parts[0] == "/status":
            if len(parts) != 2 or parts[1] not in ("online", "away"):
                self.show_message("Usage: /status online|away")
            else:
                try:
                    # STATUS_CHANGED synchronously supplies the success confirmation.
                    result = self.app.set_status(parts[1])
                    if not result["ok"]:
                        self.show_message(f"[Error] {result.get('error') or 'Could not update status.'}")
                except Exception as exc:
                    self.show_message(f"[Error] Could not update status: {exc}")
        elif command.startswith("/"):
            self.show_message(f"Unknown command: {command}. Type /help to see commands.")
        else:
            peer_id = self.app.active_peer_id
            if not peer_id:
                self.show_message("No conversation is active. Use /chat <name|number> to select a peer.")
            else:
                try:
                    result = self.app.send_message(peer_id, text)
                    if not result["ok"]:
                        self.show_message(f"[Error] {result.get('error') or 'Could not send message.'}")
                except Exception as exc:
                    self.show_message(f"[Error] Could not send message: {exc}")
        return True

    def select_chat(self, target: str) -> None:
        try:
            if target.isdecimal():
                if not self._has_listed_peers:
                    self.show_message("Run /list before selecting a peer by number.")
                    return
                try:
                    number = int(target)
                except ValueError:
                    number = None
                peer_id = self.listed_peer_ids.get(number)
                if not peer_id:
                    self.show_message("Invalid peer number. Run /list to see available numbers.")
                    return
            else:
                matches = [peer for peer in self.app.discovery.get_peers() if peer.name == target]
                if len(matches) > 1:
                    self.show_message(f"Multiple peers are named '{target}'. Use /list, then /chat <number>.")
                    return
                if not matches:
                    self.show_message(f"No available peer named '{target}'. Use /list to see available peers.")
                    return
                peer_id = matches[0].peer_id

            peer = self.app.discovery.get_peer(peer_id)
            if not peer or peer.status == "offline":
                self.show_message("That peer is offline or no longer available. Run /list to see available peers.")
                return
            result = self.app.select_peer(peer_id)
            if not result["ok"]:
                self.show_message(f"[Error] {result.get('error') or 'Could not select peer.'}")
        except Exception as exc:
            self.show_message(f"[Error] Could not select peer: {exc}")

    def show_peers(self) -> None:
        peers = self.app.discovery.get_peers()
        self.listed_peer_ids = {number: peer.peer_id for number, peer in enumerate(peers, 1)}
        self._has_listed_peers = True
        if not peers:
            self.show_message("No peers are currently available.")
            return
        lines = ["Available peers:"]
        for number, peer in enumerate(peers, 1):
            lines.append(f"  {number}. {peer.name} | {peer.ip} | {peer.status}")
        self.show_message("\n".join(lines))

    def handle_event(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, dict) else {}
        peer = payload.get("peer")
        peer = peer if isinstance(peer, dict) else {}
        name = peer.get("name") or peer.get("peer_id") or payload.get("peer_id") or "Unknown peer"
        peer_id = peer.get("peer_id") or payload.get("peer_id")
        if not peer.get("name") and peer_id:
            known_peer = self.app.discovery.get_peer(peer_id)
            if known_peer and isinstance(known_peer.name, str) and known_peer.name:
                name = known_peer.name
        if event.type in ("PEER_ONLINE", "PEER_OFFLINE", "PEER_UPDATED"):
            peer_id = peer.get("peer_id") or payload.get("peer_id")
            status = peer.get("status")
            previous_status = self._peer_statuses.get(peer_id)
            if peer_id and status:
                self._peer_statuses[peer_id] = status
            address = f" at {peer['ip']}" if peer.get("ip") else ""
            if event.type == "PEER_UPDATED":
                if previous_status and status and previous_status != status:
                    self.show_message(f"[*] {name}{address} changed status: {previous_status} -> {status}.")
            else:
                action = "is online" if event.type == "PEER_ONLINE" else "is offline"
                self.show_message(f"[*] {name} {action}{address} (status: {status or 'unknown'}).")
        elif event.type in ("PEER_CONNECTED", "PEER_DISCONNECTED"):
            action = "connected" if event.type == "PEER_CONNECTED" else "disconnected"
            self.show_message(f"[*] {name} {action}.")
        elif event.type == "MSG_RECEIVED":
            if payload.get("is_active"):
                self.show_message(f"[{name}] {payload.get('text') or ''}")
            else:
                self.show_message(f"[*] New message from {name} ({payload.get('unread_count', 0)} unread)")
        elif event.type == "MSG_SENT":
            self.show_message(f"[*] Message sent to {name}.")
        elif event.type == "CHAT_SELECTED":
            unread_messages = payload.get("unread_messages", [])
            if unread_messages:
                lines = [f"[*] Switched to {name} — {len(unread_messages)} unread"]
            else:
                lines = [f"[*] Selected {name}."]
            lines.extend(f"[{name}] {message['text']}" for message in unread_messages)
            self.show_message("\n".join(lines))
        elif event.type == "CHAT_LEFT":
            self.show_message(f"[*] Left conversation with {name}.")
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
            "  /list  List available peers, including away peers, with numbers, names, IPs and statuses.\n"
            "  /chat <name|number>  Select a peer by exact name (spaces allowed) or latest /list number.\n"
            "    All-decimal arguments are list numbers; select numeric usernames by their /list number.\n"
            "  Type normal text to message the selected peer.\n"
            "  /leave  Disconnect the selected peer and leave the conversation.\n"
            "  /status online|away  Set your presence status.\n"
            "  /quit  Shut down and exit.\n"
            "Ctrl+C or EOF also exits."
        )
