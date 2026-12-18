import contextlib
import io
import threading
import unittest
from unittest.mock import patch

from cli import TerminalUI
from main import P2PApplication
from core.protocol import encode_udp_presence


class ChatCommandTests(unittest.TestCase):
    def setUp(self):
        with patch("main.ChatTransport"), patch("main.FileTransferService"):
            self.app = P2PApplication("Local", 5001, 9999, 8001, ui="cli")
        self.app.transport.is_connected.return_value = False
        self.app.transport.connect_to_peer.return_value = True
        self.app.transport.connect_to_peer.side_effect = self.connect
        self.app.transport.send_packet.return_value = True
        self.ui = TerminalUI(self.app)
        self.app.set_event_handler(self.ui.handle_event)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def connect(self, peer):
        self.app.transport.is_connected.return_value = True
        return True

    def announce(self, peer_id="minh", name="Minh", status="online"):
        self.app.discovery._handle_presence(
            encode_udp_presence(peer_id, name, 5002, status), "127.0.0.1"
        )

    def command(self, text):
        self.output.seek(0)
        self.output.truncate()
        self.assertTrue(self.ui.handle_command(text))
        return self.output.getvalue()

    def test_select_exact_name_with_spaces_unicode_and_away_status(self):
        self.announce(name="Minh  Nguyễn", status="away")
        output = self.command(" /chat\tMinh  Nguyễn ")
        self.assertEqual(self.app.active_peer_id, "minh")
        self.assertEqual(output, "[*] Selected Minh  Nguyễn.\n")
        self.app.transport.connect_to_peer.assert_called_once()
        self.assertEqual(self.ui.listed_peer_ids, {})

    def test_duplicate_available_names_require_number(self):
        self.announce()
        self.announce("other", status="away")
        output = self.command("/chat Minh")
        self.assertIn("Multiple peers", output)
        self.assertIn("/list", output)
        self.assertIn("/chat <number>", output)
        self.assertIsNone(self.app.active_peer_id)
        self.app.transport.connect_to_peer.assert_not_called()
        self.command("/list")
        self.command("/chat 2")
        self.assertEqual(self.app.active_peer_id, "other")

    def test_number_requires_list_even_when_numeric_username_exists(self):
        self.announce(name="2")
        self.assertIn("Run /list", self.command("/chat 2"))
        self.app.transport.connect_to_peer.assert_not_called()
        self.command("/list")
        self.command("/chat 1")
        self.assertEqual(self.app.active_peer_id, "minh")

    def test_numbers_use_saved_ids_despite_reordering_and_renaming(self):
        self.announce("first", "First")
        self.announce("second", "Second")
        self.command("/list")
        self.announce("second", "Renamed", "away")
        self.announce("third", "Third")
        peers = list(reversed(self.app.discovery.get_peers()))
        with patch.object(self.app.discovery, "get_peers", return_value=peers) as get_peers:
            self.command("/chat 2")
        get_peers.assert_not_called()
        self.assertEqual(self.app.active_peer_id, "second")
        self.assertEqual(self.ui.listed_peer_ids, {1: "first", 2: "second"})

    def test_expired_number_cannot_select_replacement_with_same_name(self):
        self.announce("first", "First")
        self.announce("second", "Second")
        self.command("/list")
        with patch("core.discovery.time.monotonic", return_value=self.app.discovery.get_peer("second").last_seen + 11):
            self.app.discovery._expire_peers()
        self.announce("replacement", "Second")
        self.assertIn("offline", self.command("/chat 2"))
        self.app.transport.connect_to_peer.assert_not_called()
        self.assertIsNone(self.app.active_peer_id)
        self.assertEqual(self.ui.listed_peer_ids[2], "second")

    def test_missing_and_invalid_targets_do_not_select(self):
        self.assertIn("Usage: /chat", self.command("/chat"))
        self.assertIn("No available peer", self.command("/chat Nobody"))
        self.command("/list")
        for target in ("0", "2", "99999999999999999999", "9" * 5000, "-1", "1.5"):
            with self.subTest(target=target):
                output = self.command("/chat " + target)
                self.assertTrue("Invalid peer number" in output or "No available peer" in output)
        self.app.transport.connect_to_peer.assert_not_called()

    def test_name_resolution_rechecks_id_before_selection(self):
        self.announce()
        for current in (None, self.app.discovery.get_peer("minh")):
            if current:
                current.status = "offline"
            with self.subTest(current=current), patch.object(self.app.discovery, "get_peer", return_value=current):
                self.assertIn("offline", self.command("/chat Minh"))
        self.app.transport.connect_to_peer.assert_not_called()

    def test_selection_failures_preserve_previous_active_peer(self):
        self.announce()
        self.app.active_peer_id = "previous"
        for failure in (False, OSError("connection refused")):
            with self.subTest(failure=failure):
                self.app.transport.connect_to_peer.side_effect = failure if isinstance(failure, Exception) else None
                self.app.transport.connect_to_peer.return_value = False
                output = self.command("/chat Minh")
                self.assertIn("[Error]", output)
                self.assertNotIn("Selected", output)
                self.assertEqual(self.app.active_peer_id, "previous")

    def test_text_uses_existing_send_history_and_single_confirmation(self):
        self.app.active_peer_id = "minh"
        with patch.object(self.app, "send_message", wraps=self.app.send_message) as send:
            output = self.command("  hello  there\tfriend  ")
        send.assert_called_once_with("minh", "  hello  there\tfriend  ")
        self.assertEqual(self.app.messages["minh"][0]["text"], "hello  there\tfriend")
        self.assertEqual(output, "[*] Message sent to minh.\n")
        self.app.transport.send_packet.assert_called_once()

    def test_text_without_partner_unknown_commands_and_blank_input(self):
        self.assertIn("Use /chat", self.command("hello"))
        self.app.active_peer_id = "minh"
        for text in ("/unknown hello", "/quit extra", "", " \t "):
            output = self.command(text)
            if text.startswith("/"):
                self.assertIn("Unknown command", output)
            else:
                self.assertEqual(output, "")
        self.app.transport.send_packet.assert_not_called()

    def test_send_failures_do_not_append_history_or_confirm(self):
        self.app.active_peer_id = "minh"
        for failure in (False, OSError("connection lost")):
            with self.subTest(failure=failure):
                self.app.transport.send_packet.side_effect = failure if isinstance(failure, Exception) else None
                self.app.transport.send_packet.return_value = False
                output = self.command("hello")
                self.assertIn("[Error]", output)
                self.assertNotIn("Message sent", output)
                self.assertEqual(self.app.messages, {})

    def test_leave_disconnects_only_active_peer_preserving_history_and_services(self):
        self.app.active_peer_id = "minh"
        self.app.messages = {"minh": [{"text": "hello"}], "other": [{"text": "hi"}]}
        self.app.transport.is_connected.return_value = True
        output = self.command("/leave")
        self.app.transport.disconnect_peer.assert_called_once_with("minh", send_bye=True)
        self.assertIsNone(self.app.active_peer_id)
        self.assertEqual(self.app.messages, {"minh": [{"text": "hello"}], "other": [{"text": "hi"}]})
        self.assertEqual(output, "[*] Left conversation with minh.\n")
        self.app.transport.stop.assert_not_called()
        self.assertFalse(self.app._stopped)
        self.assertIn("Use /chat", self.command("/leave"))
        self.assertIn("Use /chat", self.command("hello"))
        self.announce()
        self.command("/chat Minh")
        self.assertEqual(self.app.active_peer_id, "minh")

    def test_leave_handles_disconnected_peer_arguments_and_errors(self):
        self.app.active_peer_id = "minh"
        self.assertIn("Usage: /leave", self.command("/leave extra"))
        self.assertEqual(self.app.active_peer_id, "minh")
        self.app.transport.disconnect_peer.assert_not_called()
        self.assertIn("Left conversation", self.command("/leave"))
        self.assertIsNone(self.app.active_peer_id)
        self.app.active_peer_id = "minh"
        self.app.transport.is_connected.return_value = True
        self.app.transport.disconnect_peer.side_effect = OSError("disconnect failed")
        output = self.command("/leave")
        self.assertIn("[Error]", output)
        self.assertNotIn("Left conversation", output)
        self.assertEqual(self.app.active_peer_id, "minh")
        with patch.object(self.app, "leave_chat", return_value={"ok": False, "error": "Cannot leave"}):
            self.assertIn("[Error] Cannot leave", self.command("/leave"))

    def test_application_leaving_another_peer_does_not_clear_active_selection(self):
        self.app.active_peer_id = "other"
        self.assertEqual(self.app.leave_chat("minh"), {"ok": True})
        self.assertEqual(self.app.active_peer_id, "other")


class LoopbackChatTests(unittest.TestCase):
    def test_two_applications_select_exchange_leave_and_reconnect(self):
        with patch("main.FileTransferService"):
            first = P2PApplication("First", 0, 0, 0, ui="cli")
            second = P2PApplication("Second", 0, 0, 0, ui="cli")
        received = threading.Event()
        disconnected = threading.Event()
        events = []

        def handle(event):
            events.append(event)
            if event.type == "MSG_RECEIVED":
                received.set()
            elif event.type == "PEER_DISCONNECTED":
                disconnected.set()

        second.set_event_handler(handle)
        for app in (first, second):
            app.transport.start()
            self.addCleanup(app.stop)
            app.tcp_port = app.transport._server_sock.getsockname()[1]
        for local, remote in ((first, second), (second, first)):
            local.discovery._handle_presence(
                encode_udp_presence(remote.peer_id, remote.name, remote.tcp_port, "online"), "127.0.0.1"
            )
        ui = TerminalUI(first)
        first.set_event_handler(ui.handle_event)
        with contextlib.redirect_stdout(io.StringIO()):
            ui.handle_command("/list")
            ui.handle_command("/chat 1")
            self.assertEqual(first.active_peer_id, second.peer_id)
            ui.handle_command("hello from first")
            self.assertTrue(received.wait(3), "second application did not receive message")
            received.clear()
            self.assertTrue(second.select_peer(first.peer_id)["ok"])
            reply_received = threading.Event()

            def first_handler(event):
                ui.handle_event(event)
                if event.type == "MSG_RECEIVED":
                    reply_received.set()

            first.set_event_handler(first_handler)
            self.assertTrue(second.send_message(first.peer_id, "reply from second")["ok"])
            self.assertTrue(reply_received.wait(3), "first application did not receive reply")
            ui.handle_command("/leave")
            self.assertIsNone(first.active_peer_id)
            self.assertTrue(disconnected.wait(3), "second application did not receive BYE")
            self.assertFalse(second.transport.is_connected(first.peer_id))
            self.assertEqual(first.messages[second.peer_id][1]["text"], "hello from first")
            self.assertEqual(second.messages[first.peer_id][1]["text"], "hello from first")
            ui.handle_command("/chat Second")
            self.assertEqual(first.active_peer_id, second.peer_id)
            ui.handle_command("after reconnect")
            self.assertTrue(received.wait(3), "second application did not receive after reconnect")


if __name__ == "__main__":
    unittest.main()
