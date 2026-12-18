import builtins
import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from cli import TerminalUI
from main import P2PApplication, main
from core.models import Event, Peer
from core.protocol import encode_udp_presence


class TerminalUITests(unittest.TestCase):
    def setUp(self):
        self.app = Mock(name="application")
        self.app.name = "Configured user"
        self.app.tcp_port = 6123
        self.app.udp_port = 9123
        self.app.active_peer_id = None
        self.ui = TerminalUI(self.app)
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__()
        self.addCleanup(self.redirect.__exit__, None, None, None)

    def test_help_lists_only_supported_commands(self):
        self.assertTrue(self.ui.handle_command(" /help "))
        output = self.output.getvalue()
        self.assertIn("/help", output)
        self.assertIn("/quit", output)
        for text in ("/list", "/status online|away", "away peers", "IP"):
            self.assertIn(text, output)
        for text in ("/chat <name|number>", "/leave", "normal text", "numeric usernames"):
            self.assertIn(text, output)
        self.assertIn("/send <file_path>", output)

    def test_list_numbers_peers_and_stores_exact_ids_with_duplicate_names(self):
        self.app.discovery.get_peers.return_value = [
            Peer("id-2", "Minh", "192.168.1.3", 5003, "away"),
            Peer("id-1", "Minh", "192.168.1.2", 5002),
        ]
        self.assertTrue(self.ui.handle_command(" /list "))
        self.app.discovery.get_peers.assert_called_once_with()
        self.assertIn("1. Minh | 192.168.1.3 | away", self.output.getvalue())
        self.assertIn("2. Minh | 192.168.1.2 | online", self.output.getvalue())
        self.assertEqual(self.ui.listed_peer_ids, {1: "id-2", 2: "id-1"})

        self.app.discovery.get_peers.return_value = [Peer("new", "Lan", "192.168.1.4", 5004)]
        for event_type, peer_id, status in (
            ("PEER_OFFLINE", "id-2", "offline"),
            ("PEER_UPDATED", "id-1", "away"),
            ("PEER_ONLINE", "new", "online"),
        ):
            self.ui.handle_event(Event(event_type, {"peer": {"peer_id": peer_id, "status": status}}))
            self.assertEqual(self.ui.listed_peer_ids, {1: "id-2", 2: "id-1"})
        self.ui.handle_command("/list")
        self.assertEqual(self.ui.listed_peer_ids, {1: "new"})

    def test_empty_list_clears_previous_number_mapping(self):
        self.ui.listed_peer_ids = {1: "old"}
        self.app.discovery.get_peers.return_value = []
        self.ui.handle_command("/list")
        self.assertIn("No peers are currently available", self.output.getvalue())
        self.assertEqual(self.ui.listed_peer_ids, {})

    def test_list_and_help_reject_arguments_without_side_effects(self):
        self.ui.listed_peer_ids = {1: "old"}
        for command in ("/list", "/help"):
            for arguments in ("extra", "extra more"):
                with self.subTest(command=command, arguments=arguments):
                    self.assertTrue(self.ui.handle_command(f"{command} {arguments}"))
                    self.assertIn(f"Usage: {command}", self.output.getvalue())
        self.app.discovery.get_peers.assert_not_called()
        self.assertEqual(self.ui.listed_peer_ids, {1: "old"})

    def test_status_application_errors_are_displayed(self):
        self.app.set_status.return_value = {"ok": False, "error": "Status unavailable"}
        self.assertTrue(self.ui.handle_command("/status away"))
        self.assertIn("[Error] Status unavailable", self.output.getvalue())
        self.app.set_status.assert_called_once_with("away")
        self.app.set_status.side_effect = RuntimeError("Broadcast failed")
        self.assertTrue(self.ui.handle_command("/status online"))
        self.assertIn("Broadcast failed", self.output.getvalue())

    def test_blank_input_is_ignored(self):
        for text in ("", " ", "\t"):
            self.assertTrue(self.ui.handle_command(text))
        self.assertEqual(self.output.getvalue(), "")

    def test_unknown_commands_and_text_are_safe(self):
        self.assertTrue(self.ui.handle_command("/nope"))
        self.assertTrue(self.ui.handle_command("hello"))
        self.assertTrue(self.ui.handle_command("/quit extra"))
        self.assertIn("Unknown command: /nope", self.output.getvalue())
        self.assertIn("Use /chat", self.output.getvalue())
        self.app.send_message.assert_not_called()

    def test_exits_and_errors_always_stop_inside_redirection(self):
        for result in ("/quit", KeyboardInterrupt(), EOFError(), RuntimeError("input failed")):
            with self.subTest(result=result):
                self.app.reset_mock()
                active = []

                @contextlib.contextmanager
                def redirected():
                    active.append(True)
                    try:
                        yield
                    finally:
                        active.pop()

                def start():
                    self.assertTrue(active)
                    self.app.set_event_handler.assert_called_once_with(self.ui.handle_event)
                    self.ui.handle_event(Event("PEER_ONLINE", {"peer": {"name": "Minh"}}))

                def stop():
                    self.assertTrue(active)
                    self.ui.handle_event(Event("PEER_DISCONNECTED", {"peer_id": "minh"}))

                self.app.start.side_effect = start
                self.app.stop.side_effect = stop
                with patch("cli.patch_stdout", side_effect=redirected), patch("cli.PromptSession") as session:
                    session.return_value.prompt.side_effect = [result]
                    if isinstance(result, RuntimeError):
                        with self.assertRaisesRegex(RuntimeError, "input failed"):
                            self.ui.run()
                    else:
                        self.ui.run()
                self.app.stop.assert_called_once_with()
                self.assertEqual(self.app.set_event_handler.call_args.args, (None,))
                self.assertFalse(active)

    def test_session_or_startup_failure_still_cleans_up(self):
        for boundary in ("session", "services"):
            with self.subTest(boundary=boundary), patch("cli.patch_stdout"), patch("cli.PromptSession") as session:
                self.app.reset_mock()
                if boundary == "session":
                    session.side_effect = RuntimeError("startup failed")
                else:
                    self.app.start.side_effect = RuntimeError("startup failed")
                with self.assertRaisesRegex(RuntimeError, "startup failed"):
                    self.ui.run()
                self.app.stop.assert_called_once_with()

    def test_banner_uses_configuration(self):
        with patch("cli.patch_stdout"), patch("cli.PromptSession") as session:
            session.return_value.prompt.return_value = "/quit"
            self.ui.run()
        output = self.output.getvalue()
        for text in ("LAN CHAT & FILE SHARING", "Username: Configured user", "TCP port: 6123", "UDP port: 9123", "/help"):
            self.assertIn(text, output)

    def test_known_events_render_and_optional_fields_are_safe(self):
        cases = [
            ("PEER_ONLINE", {"peer": {"name": "Minh", "status": "online"}}, "Minh is online"),
            ("PEER_OFFLINE", {}, "is offline"),
            ("PEER_CONNECTED", {"peer_id": "minh"}, "minh connected"),
            ("PEER_DISCONNECTED", {}, "disconnected"),
            ("MSG_RECEIVED", {"peer_id": "minh", "text": "Hello", "is_active": True}, "[minh] Hello"),
            ("MSG_RECEIVED", {}, "Unknown peer"),
            ("MSG_SENT", {}, "Message sent"),
            ("CHAT_SELECTED", {}, "Selected"),
            ("STATUS_CHANGED", {"status": "away"}, "Status: away"),
            ("FILE_ERROR", {}, "Unknown file error"),
            ("FUTURE_EVENT", {}, "Event: FUTURE_EVENT"),
            ("FUTURE_EVENT", None, "Event: FUTURE_EVENT"),
        ]
        for event_type, payload, expected in cases:
            with self.subTest(event_type=event_type, payload=payload):
                self.output.seek(0)
                self.output.truncate()
                self.ui.handle_event(Event(event_type, payload))
                self.assertIn(expected, self.output.getvalue())

    def test_peer_updates_only_report_known_status_transitions(self):
        for payload in ({}, {"peer": None}, {"peer": {"peer_id": "minh", "status": "online"}}):
            self.ui.handle_event(Event("PEER_UPDATED", payload))
        self.assertEqual(self.output.getvalue(), "")
        self.ui.handle_event(Event("PEER_UPDATED", {
            "peer": {"peer_id": "minh", "name": "Minh", "status": "online", "ip": "127.0.0.2"},
        }))
        self.assertEqual(self.output.getvalue(), "")
        self.ui.handle_event(Event("PEER_UPDATED", {
            "peer": {"peer_id": "minh", "name": "Minh", "status": "away", "ip": "127.0.0.2"},
        }))
        self.assertIn("Minh at 127.0.0.2 changed status: online -> away", self.output.getvalue())

    def test_packets_and_transfer_progress_do_not_dump_internal_data(self):
        for event_type in ("FILE_PACKET_RECEIVED", "FILE_PROGRESS"):
            self.ui.handle_event(Event(event_type, {"binary_data": b"private", "percent": 50}))
        self.assertEqual(self.output.getvalue(), "")


class TerminalDiscoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        with patch("main.ChatTransport"), patch("main.FileTransferService"):
            self.app = P2PApplication("Local", 5001, 9999, 8001, ui="cli")
        self.ui = TerminalUI(self.app)
        self.app.set_event_handler(self.ui.handle_event)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def announce(self, status="online", name="Minh"):
        self.app.discovery._handle_presence(encode_udp_presence("minh", name, 5002, status), "127.0.0.2")

    def test_valid_status_updates_confirm_once_through_existing_event(self):
        with patch.object(self.app.discovery, "broadcast_now") as broadcast:
            for status in ("away", "online", "online"):
                with self.subTest(status=status):
                    self.output.seek(0)
                    self.output.truncate()
                    broadcast.reset_mock()
                    self.assertTrue(self.ui.handle_command(f" /status\t{status} "))
                    self.assertEqual(self.app.discovery.status, status)
                    broadcast.assert_called_once_with()
                    self.assertEqual(self.output.getvalue(), f"[*] Status: {status}.\n")

    def test_invalid_status_arguments_preserve_current_status(self):
        for previous in ("online", "away"):
            for text in ("/status", "/status busy", "/status offline", "/status ONLINE", "/status away extra", "/status online away"):
                with self.subTest(previous=previous, text=text), patch.object(self.app, "set_status") as set_status:
                    self.output.seek(0)
                    self.output.truncate()
                    self.app.discovery.status = previous
                    self.assertTrue(self.ui.handle_command(text))
                    self.assertEqual(self.app.discovery.status, previous)
                    set_status.assert_not_called()
                    self.assertEqual(self.output.getvalue(), "Usage: /status online|away\n")

    def test_presence_route_suppresses_repeats_and_reports_transitions(self):
        self.announce()
        self.assertIn("Minh is online at 127.0.0.2", self.output.getvalue())
        self.output.seek(0)
        self.output.truncate()
        self.announce()
        self.announce(name="Renamed")
        self.announce(name="Renamed")
        self.assertEqual(self.output.getvalue(), "")
        for status, previous in (("away", "online"), ("online", "away")):
            self.output.seek(0)
            self.output.truncate()
            self.announce(status=status, name="Renamed")
            self.announce(status=status, name="Renamed")
            self.assertEqual(self.output.getvalue(), f"[*] Renamed at 127.0.0.2 changed status: {previous} -> {status}.\n")
        self.ui.handle_command("/list")
        self.assertEqual(self.ui.listed_peer_ids, {1: "minh"})
        with patch("core.discovery.time.monotonic", return_value=self.app.discovery.get_peer("minh").last_seen + 10):
            self.app.discovery._expire_peers()
            self.app.discovery._expire_peers()
        self.assertEqual(self.output.getvalue().count("Renamed is offline"), 1)
        self.assertEqual(self.ui.listed_peer_ids, {1: "minh"})
        self.ui.handle_command("/list")
        self.assertEqual(self.ui.listed_peer_ids, {})
        self.announce(status="away")
        self.assertIn("Minh is online at 127.0.0.2 (status: away)", self.output.getvalue())


class InterfaceSelectionTests(unittest.TestCase):
    def test_default_and_explicit_web_start_only_web_services(self):
        for options in ([], ["--ui", "web"]):
            with self.subTest(options=options), patch("main.P2PApplication") as application, \
                    patch("cli.TerminalUI") as terminal, patch("main.time.sleep", side_effect=KeyboardInterrupt), \
                    contextlib.redirect_stdout(io.StringIO()):
                main(["--name", "Quan"] + options)
                self.assertEqual(application.call_args.kwargs["ui"], "web")
                application.return_value.start.assert_called_once_with()
                application.return_value.stop.assert_called_once_with()
                terminal.assert_not_called()

    def test_cli_selects_terminal_and_uses_same_name_for_both_transports(self):
        with patch("main.ChatTransport") as transport, patch("main.DiscoveryService") as discovery, \
                patch("main.FileTransferService"), patch("main.WebAppServer") as web, \
                patch("cli.PromptSession") as session, patch("cli.patch_stdout"), \
                contextlib.redirect_stdout(io.StringIO()):
            session.return_value.prompt.return_value = "/quit"
            main(["--name", "  Quan|Minh  ", "--ui", "cli", "--bcast", "127.255.255.255"])
        web.assert_not_called()
        self.assertEqual(transport.call_args.kwargs["my_name"], "Quan_Minh")
        self.assertEqual(discovery.call_args.kwargs["my_name"], "Quan_Minh")
        transport.return_value.start.assert_called_once_with()
        transport.return_value.stop.assert_called_once_with()
        discovery.return_value.start.assert_called_once_with()
        self.assertEqual(discovery.call_args.kwargs["bcast"], "127.255.255.255")

    def test_blank_display_name_is_rejected_before_startup(self):
        stderr = io.StringIO()
        with patch("main.P2PApplication") as application, contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                main(["--name", " \t "])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("Display name must not be blank", stderr.getvalue())
        application.assert_not_called()

    def test_invalid_ui_is_rejected_before_startup(self):
        with patch("main.P2PApplication") as application, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["--name", "Quan", "--ui", "invalid"])
        self.assertEqual(raised.exception.code, 2)
        application.assert_not_called()

    def test_missing_cli_dependency_has_install_instruction_and_web_still_runs(self):
        original_import = builtins.__import__

        def without_cli(name, *args, **kwargs):
            if name == "cli" or name.startswith("prompt_toolkit"):
                raise ModuleNotFoundError("No module named 'prompt_toolkit'", name="prompt_toolkit")
            return original_import(name, *args, **kwargs)

        stderr = io.StringIO()
        with patch("builtins.__import__", side_effect=without_cli), patch("main.P2PApplication") as application, \
                contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["--name", "Quan", "--ui", "cli"])
            self.assertEqual(raised.exception.code, 1)
            application.assert_not_called()
            self.assertIn("python -m pip install -r requirements.txt", stderr.getvalue())
            with patch("main.time.sleep", side_effect=KeyboardInterrupt):
                main(["--name", "Quan"])
            application.return_value.start.assert_called_once_with()

    def test_events_reach_selected_handler_after_state_locks_are_released(self):
        with patch("main.ChatTransport"), patch("main.DiscoveryService"), patch("main.FileTransferService"):
            app = P2PApplication("Quan", 5001, 9999, 8001, ui="cli")

        def handle(event):
            self.assertTrue(app._state_lock.acquire(blocking=False))
            app._state_lock.release()
            self.assertEqual(app.messages["minh"][0]["text"], "Hello")

        handler = Mock(side_effect=handle)
        app.set_event_handler(handler)
        event = Event("MSG_RECEIVED", {"peer_id": "minh", "text": "Hello"})
        app.route_event(event)
        handler.assert_called_once_with(event)


if __name__ == "__main__":
    unittest.main()
