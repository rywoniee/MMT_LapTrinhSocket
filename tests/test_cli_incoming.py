import threading
import unittest
from unittest.mock import patch

from cli import TerminalUI
from main import P2PApplication
from core.models import Event
from core.protocol import encode_udp_presence


class IncomingMessageTests(unittest.TestCase):
    def setUp(self):
        with patch("main.ChatTransport"), patch("main.FileTransferService"):
            self.app = P2PApplication("Quan", 5001, 9999, 8001, ui="cli")
        self.app.transport.is_connected.return_value = True
        self.ui = TerminalUI(self.app)
        self.output = []
        self.ui.show_message = self.output.append
        self.app.set_event_handler(self.ui.handle_event)
        self.announce("minh", "Minh")
        self.announce("huy", "Huy")
        self.output.clear()

    def announce(self, peer_id, name):
        self.app.discovery._handle_presence(
            encode_udp_presence(peer_id, name, 5002, "online"), "127.0.0.1"
        )

    def receive(self, peer_id, text):
        self.app.route_event(Event("MSG_RECEIVED", {"peer_id": peer_id, "text": text}))

    def unread(self, peer_id):
        return self.app.discovery.get_peer(peer_id).unread_count

    def test_active_messages_display_in_order_once_without_unread(self):
        self.ui.handle_command("/chat Minh")
        self.output.clear()
        for text in ("Hello Quan", "Second message", "Third message"):
            self.receive("minh", text)
        self.assertEqual(self.output, ["[Minh] Hello Quan", "[Minh] Second message", "[Minh] Third message"])
        self.assertEqual(self.unread("minh"), 0)
        self.assertEqual(len(self.app.messages["minh"]), 3)
        self.assertTrue(all(not m["unread"] for m in self.app.messages["minh"]))

    def test_no_active_conversation_and_independent_background_counts(self):
        self.receive("huy", "Are you there?")
        self.receive("minh", "Hello")
        self.receive("huy", "Check my file.")
        self.assertIsNone(self.app.active_peer_id)
        self.assertEqual(self.output, [
            "[*] New message from Huy (1 unread)",
            "[*] New message from Minh (1 unread)",
            "[*] New message from Huy (2 unread)",
        ])
        self.assertEqual((self.unread("huy"), self.unread("minh")), (2, 1))
        self.output.clear()
        self.ui.handle_command("/chat Minh")
        self.receive("huy", "Still waiting")
        self.receive("minh", "Live message")
        self.assertEqual(self.output, [
            "[*] Switched to Minh — 1 unread\n[Minh] Hello",
            "[*] New message from Huy (3 unread)", "[Minh] Live message",
        ])
        self.assertEqual((self.unread("huy"), self.unread("minh")), (3, 0))

    def test_switch_replays_only_unread_incoming_text_from_mixed_history(self):
        self.ui.handle_command("/chat Huy")
        self.receive("huy", "Already seen")
        self.ui.handle_command("/chat Minh")
        self.receive("huy", "Unread first")
        self.app.send_message("huy", "Outgoing between incoming messages")
        self.app._append_system_msg("huy", "System entry")
        self.receive("huy", "Unread second")
        self.app.send_message("huy", "Outgoing at end of history")
        self.output.clear()
        self.ui.handle_command("/chat Huy")
        self.assertEqual(self.output, [
            "[*] Switched to Huy — 2 unread\n[Huy] Unread first\n[Huy] Unread second"
        ])
        self.assertEqual(self.unread("huy"), 0)
        self.assertEqual(len(self.app.messages["huy"]), 6)
        self.assertTrue(all(not m.get("unread") for m in self.app.messages["huy"]))
        self.output.clear()
        self.ui.handle_command("/chat Huy")
        self.ui.handle_command("/chat Minh")
        self.ui.handle_command("/chat Huy")
        self.assertTrue(all("[Huy]" not in line for line in self.output))
        self.assertEqual(len(self.app.messages["huy"]), 6)

    def test_failed_selection_preserves_unread_and_previous_conversation(self):
        self.ui.handle_command("/chat Minh")
        self.receive("huy", "Pending")
        self.app.transport.is_connected.return_value = False
        self.app.transport.connect_to_peer.return_value = False
        self.output.clear()
        self.ui.handle_command("/chat Huy")
        self.assertEqual(self.app.active_peer_id, "minh")
        self.assertEqual(self.unread("huy"), 1)
        self.assertTrue(self.app.messages["huy"][0]["unread"])
        self.assertNotIn("[Huy] Pending", "\n".join(self.output))
        self.app.transport.is_connected.return_value = True
        self.ui.handle_command("/chat Huy")
        self.assertEqual("\n".join(self.output).count("[Huy] Pending"), 1)

    def test_message_during_connection_setup_is_replayed_once(self):
        self.ui.handle_command("/chat Minh")
        self.receive("huy", "Before selection")
        self.app.transport.is_connected.return_value = False

        def connect(peer):
            receiver = threading.Thread(target=self.receive, args=("huy", "During connection"))
            receiver.start()
            receiver.join(timeout=2)
            self.assertFalse(receiver.is_alive(), "connection setup blocked the receiver")
            self.app.transport.is_connected.return_value = True
            return True

        self.app.transport.connect_to_peer.side_effect = connect
        self.output.clear()
        self.ui.handle_command("/chat Huy")
        self.assertEqual(self.output, [
            "[*] New message from Huy (2 unread)",
            "[*] Switched to Huy — 2 unread\n[Huy] Before selection\n[Huy] During connection",
        ])
        self.assertEqual(self.unread("huy"), 0)
        self.assertEqual(len(self.app.messages["huy"]), 2)

    def test_message_at_selection_commit_waits_until_unread_replay_is_delivered(self):
        self.receive("huy", "Pending before switch")
        attempting_receipt = threading.Event()
        receiver_finished = threading.Event()

        def receive_during_reset():
            attempting_receipt.set()
            self.receive("huy", "Arrived at switch")
            receiver_finished.set()

        receiver = threading.Thread(target=receive_during_reset)
        reset = self.app.discovery.reset_unread

        def reset_while_receiving(peer_id):
            receiver.start()
            self.assertTrue(attempting_receipt.wait(2))
            reset(peer_id)

        def handle(event):
            if event.type == "CHAT_SELECTED":
                self.assertFalse(receiver_finished.is_set())
                self.assertEqual(len(self.app.messages["huy"]), 1)
            self.ui.handle_event(event)

        self.app.set_event_handler(handle)
        self.output.clear()
        with patch.object(self.app.discovery, "reset_unread", side_effect=reset_while_receiving):
            try:
                self.ui.handle_command("/chat Huy")
            finally:
                receiver.join(timeout=2)
        self.assertFalse(receiver.is_alive())
        self.assertTrue(receiver_finished.is_set())
        self.assertEqual(self.output, [
            "[*] Switched to Huy — 1 unread\n[Huy] Pending before switch",
            "[Huy] Arrived at switch",
        ])
        self.assertEqual(self.unread("huy"), 0)
        self.assertEqual(len(self.app.messages["huy"]), 2)

    def test_failed_connection_with_concurrent_receipt_keeps_both_unread(self):
        self.receive("huy", "Before failure")
        self.app.transport.is_connected.return_value = False

        def connect(peer):
            self.receive("huy", "During failed connection")
            return False

        self.app.transport.connect_to_peer.side_effect = connect
        self.ui.handle_command("/chat Huy")
        self.assertIsNone(self.app.active_peer_id)
        self.assertEqual(self.unread("huy"), 2)
        self.assertTrue(all(m["unread"] for m in self.app.messages["huy"]))

    def test_disconnect_during_selection_does_not_consume_unread(self):
        self.receive("huy", "Pending")
        self.app.transport.is_connected.return_value = False

        def connect(peer):
            self.app.route_event(Event("PEER_DISCONNECTED", {"peer_id": peer.peer_id}))
            return True

        self.app.transport.connect_to_peer.side_effect = connect
        self.output.clear()
        self.ui.handle_command("/chat Huy")
        self.assertIsNone(self.app.active_peer_id)
        self.assertEqual(self.unread("huy"), 1)
        self.assertNotIn("[Huy] Pending", "\n".join(self.output))
        self.assertIn("[Error]", self.output[-1])

    def test_disconnect_clears_only_active_peer_and_preserves_pending_history(self):
        self.ui.handle_command("/chat Minh")
        self.receive("minh", "Seen")
        self.receive("huy", "Pending")
        self.app.route_event(Event("PEER_DISCONNECTED", {"peer_id": "huy"}))
        self.assertEqual(self.app.active_peer_id, "minh")
        self.output.clear()
        self.app.route_event(Event("PEER_DISCONNECTED", {"peer_id": "minh"}))
        self.assertIsNone(self.app.active_peer_id)
        self.assertFalse(self.app.discovery.get_peer("minh").connected)
        self.assertEqual(self.output, ["[*] Minh disconnected."])
        self.receive("minh", "After disconnect")
        self.assertEqual((self.unread("minh"), self.unread("huy")), (1, 1))
        self.ui.handle_command("/chat Minh")
        self.assertEqual(self.output[-1], "[*] Switched to Minh — 1 unread\n[Minh] After disconnect")
        self.assertEqual(len(self.app.messages["minh"]), 3)

    def test_missing_metadata_counts_survive_discovery_updates_and_expiration(self):
        self.receive("unknown-id", "Before discovery")
        self.receive("unknown-id", "Also before discovery")
        self.assertEqual(self.output, [
            "[*] New message from unknown-id (1 unread)",
            "[*] New message from unknown-id (2 unread)",
        ])
        self.announce("unknown-id", "Huy")
        self.assertEqual(self.unread("unknown-id"), 2)
        with patch("core.discovery.time.monotonic", return_value=self.app.discovery.get_peer("unknown-id").last_seen + 11):
            self.app.discovery._expire_peers()
        self.announce("unknown-id", "Renamed")
        self.assertEqual(self.unread("unknown-id"), 2)
        self.ui.handle_command("/chat Renamed")
        self.assertEqual(self.output[-1],
                         "[*] Switched to Renamed — 2 unread\n[Renamed] Before discovery\n[Renamed] Also before discovery")
        self.assertEqual(self.unread("unknown-id"), 0)
        self.app.route_event(Event("PEER_DISCONNECTED", {"peer_id": "missing"}))
        self.assertEqual(self.output[-1], "[*] missing disconnected.")

    def test_existing_file_unread_behavior_is_preserved_without_replaying_text(self):
        payload = {"peer_id": "huy", "transfer_id": "file-1", "direction": "incoming"}
        self.app.route_event(Event("FILE_PROGRESS", payload))
        self.app.route_event(Event("FILE_PROGRESS", payload))
        self.receive("huy", "Text after file")
        self.assertEqual(self.unread("huy"), 2)
        self.ui.handle_command("/chat Huy")
        self.assertEqual(self.output[-1], "[*] Switched to Huy — 1 unread\n[Huy] Text after file")
        self.assertEqual(self.unread("huy"), 0)
        self.assertEqual([m["kind"] for m in self.app.messages["huy"]], ["file", "text"])

    def test_web_selection_still_resets_badge_and_keeps_full_history(self):
        with patch("main.ChatTransport"), patch("main.FileTransferService"), patch("main.WebAppServer"):
            app = P2PApplication("Web", 5001, 9999, 8001)
        app.discovery._handle_presence(encode_udp_presence("huy", "Huy", 5002, "online"), "127.0.0.1")
        app.route_event(Event("MSG_RECEIVED", {"peer_id": "huy", "text": "Hello web"}))
        self.assertEqual(app.get_state()["peers"][0]["unread_count"], 1)
        self.assertEqual(app.select_peer("huy"), {"ok": True})
        state = app.get_state()
        self.assertEqual(state["active_peer_id"], "huy")
        self.assertEqual(state["peers"][0]["unread_count"], 0)
        self.assertEqual(state["messages"]["huy"][0]["text"], "Hello web")
        self.assertEqual(app.web_app.push_event.call_args.args[0].type, "CHAT_SELECTED")

    def test_web_disconnect_keeps_selected_history_and_pending_unread(self):
        with patch("main.ChatTransport"), patch("main.FileTransferService"), patch("main.WebAppServer"):
            app = P2PApplication("Web", 5001, 9999, 8001)
        for peer_id, name in (("minh", "Minh"), ("huy", "Huy")):
            app.discovery._handle_presence(encode_udp_presence(peer_id, name, 5002, "online"), "127.0.0.1")
        self.assertTrue(app.select_peer("minh")["ok"])
        app.route_event(Event("MSG_RECEIVED", {"peer_id": "minh", "text": "Read in web"}))
        app.route_event(Event("MSG_RECEIVED", {"peer_id": "huy", "text": "Unread in web"}))
        app.route_event(Event("PEER_DISCONNECTED", {"peer_id": "minh"}))
        state = app.get_state()
        self.assertEqual(state["active_peer_id"], "minh")
        self.assertFalse(app.discovery.get_peer("minh").connected)
        self.assertEqual(app.discovery.get_peer("huy").unread_count, 1)
        self.assertEqual(state["messages"]["minh"][0]["text"], "Read in web")
        self.assertTrue(state["messages"]["huy"][0]["unread"])
        self.assertEqual(app.web_app.push_event.call_args.args[0].type, "PEER_DISCONNECTED")


class ThreeApplicationLoopbackTests(unittest.TestCase):
    def test_active_background_switch_and_unexpected_disconnect(self):
        apps = []
        outputs = []
        received_counts = [0, 0, 0]
        disconnected_counts = [0, 0, 0]
        changed = threading.Condition()
        for index, name in enumerate(("Quan", "Minh", "Huy")):
            with patch("main.FileTransferService"):
                app = P2PApplication(name, 0, 0, 0, ui="cli")
            self.addCleanup(app.stop)
            app.transport.start()
            app.tcp_port = app.transport._server_sock.getsockname()[1]
            ui = TerminalUI(app)
            output = []
            ui.show_message = output.append

            def handle(event, index=index, ui=ui):
                ui.handle_event(event)
                with changed:
                    if event.type == "MSG_RECEIVED":
                        received_counts[index] += 1
                    elif event.type == "PEER_DISCONNECTED":
                        disconnected_counts[index] += 1
                    changed.notify_all()

            app.set_event_handler(handle)
            apps.append(app)
            outputs.append(output)

        for local in apps:
            for remote in apps:
                if local is not remote:
                    local.discovery._handle_presence(
                        encode_udp_presence(remote.peer_id, remote.name, remote.tcp_port, "online"), "127.0.0.1"
                    )
        quan, minh, huy = apps
        self.assertTrue(quan.select_peer(minh.peer_id)["ok"])
        with changed:
            self.assertTrue(changed.wait_for(
                lambda: minh.transport.is_connected(quan.peer_id), timeout=3))
        self.assertTrue(minh.select_peer(quan.peer_id)["ok"])
        self.assertTrue(huy.select_peer(quan.peer_id)["ok"])
        outputs[0].clear()
        self.assertTrue(minh.send_message(quan.peer_id, "Active conversation")["ok"])
        with changed:
            self.assertTrue(changed.wait_for(lambda: received_counts[0] == 1, timeout=3))
        self.assertTrue(huy.send_message(quan.peer_id, "Background first")["ok"])
        self.assertTrue(huy.send_message(quan.peer_id, "Background second")["ok"])
        with changed:
            self.assertTrue(changed.wait_for(lambda: received_counts[0] == 3, timeout=3))
        self.assertIn("[Minh] Active conversation", outputs[0])
        self.assertIn("[*] New message from Huy (1 unread)", outputs[0])
        self.assertIn("[*] New message from Huy (2 unread)", outputs[0])
        self.assertTrue(quan.select_peer(huy.peer_id)["ok"])
        self.assertEqual(outputs[0][-1],
                         "[*] Switched to Huy — 2 unread\n[Huy] Background first\n[Huy] Background second")
        self.assertEqual(quan.discovery.get_peer(huy.peer_id).unread_count, 0)
        self.assertTrue(quan.select_peer(huy.peer_id)["ok"])
        self.assertEqual("\n".join(outputs[0]).count("[Huy] Background first"), 1)
        self.assertEqual("\n".join(outputs[0]).count("[Huy] Background second"), 1)
        remote_socket = huy.transport._connections[quan.peer_id]
        huy.transport._close_socket(remote_socket)
        with changed:
            self.assertTrue(changed.wait_for(lambda: disconnected_counts[0] == 1, timeout=3))
        quan.stop()
        self.assertEqual("\n".join(outputs[0]).count("Huy disconnected."), 1)
        self.assertIsNone(quan.active_peer_id)
        self.assertFalse(quan.transport.is_connected(huy.peer_id))
        self.assertEqual([m["text"] for m in quan.messages[huy.peer_id] if m["kind"] == "text"],
                         ["Background first", "Background second"])


if __name__ == "__main__":
    unittest.main()
