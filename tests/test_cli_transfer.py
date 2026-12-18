import asyncio
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from prompt_toolkit import PromptSession
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.patch_stdout import patch_stdout

from cli import TerminalUI
from core.file_transfer import FileTransferService
from main import P2PApplication
from core.models import Event, Peer
from core.protocol import encode_udp_presence
from web.web_app import WebAppServer


class SendCommandTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "course slides.pdf"
        self.path.write_bytes(b"slides")
        self.app = Mock()
        self.app.active_peer_id = "minh"
        self.app.send_file.return_value = {"ok": True, "transfer_id": "abc"}
        self.ui = TerminalUI(self.app)
        self.output = []
        self.ui.show_message = self.output.append

    def test_missing_empty_and_unclosed_arguments(self):
        for argument in ("", "   ", '""', "''", '"unclosed', "'unclosed"):
            with self.subTest(argument=argument):
                self.assertTrue(self.ui.handle_command("/send " + argument))
                self.assertIn("Usage: /send <file_path>", self.output[-1])
        self.app.send_file.assert_not_called()

    def test_requires_active_partner(self):
        self.app.active_peer_id = None
        self.ui.handle_command(f"/send {self.path}")
        self.assertIn("Use /chat", self.output[-1])
        self.app.send_file.assert_not_called()

    def test_paths_with_spaces_and_matching_quotes(self):
        for argument in (str(self.path), f'"{self.path}"', f"'{self.path}'"):
            with self.subTest(argument=argument):
                self.ui.handle_command("/send " + argument)
                self.app.send_file.assert_called_with("minh", str(self.path), cleanup_after=False)

    def test_windows_drive_unc_and_relative_backslashes_are_preserved(self):
        for path in (r"D:\Course Files\new slides.pdf", r"\\server\share\a b.pdf", r".\Course Files\test.pdf"):
            for argument in (path, f'"{path}"'):
                with self.subTest(argument=argument), patch("cli.os.stat", return_value=self.path.stat()):
                    self.ui.handle_command("/send " + argument)
                    self.app.send_file.assert_called_with("minh", path, cleanup_after=False)

    def test_relative_path_uses_working_directory(self):
        previous = os.getcwd()
        try:
            os.chdir(self.path.parent)
            self.ui.handle_command("/send " + self.path.name)
        finally:
            os.chdir(previous)
        self.app.send_file.assert_called_once_with("minh", self.path.name, cleanup_after=False)

    def test_missing_directory_and_permission_errors(self):
        for path in (self.path.parent / "missing.pdf", self.path.parent):
            with self.subTest(path=path):
                self.ui.handle_command(f"/send {path}")
                self.assertIn("[File error]", self.output[-1])
        with patch("cli.os.stat", side_effect=PermissionError("Access denied")):
            self.ui.handle_command(f"/send {self.path}")
        self.assertIn("Access denied", self.output[-1])
        self.app.send_file.assert_not_called()

    def test_transfer_start_errors_do_not_break_command_loop(self):
        self.app.send_file.return_value = {"ok": False, "error": "Unavailable peer"}
        self.assertTrue(self.ui.handle_command(f"/send {self.path}"))
        self.assertIn("Unavailable peer", self.output[-1])
        self.app.send_file.side_effect = OSError("Cannot start worker")
        self.assertTrue(self.ui.handle_command(f"/send {self.path}"))
        self.assertIn("Cannot start worker", self.output[-1])


class TransferNotificationTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.app.discovery.get_peer.return_value = Peer("minh", "Minh", "127.0.0.1", 5002)
        self.ui = TerminalUI(self.app)
        self.output = []
        self.ui.show_message = self.output.append

    def progress(self, percent=0, **changes):
        payload = {"peer_id": "minh", "transfer_id": "abc", "filename": "slides.pdf",
                   "direction": "outgoing", "percent": percent, "status": "sending"}
        payload.update(changes)
        self.ui.handle_event(Event("FILE_PROGRESS", payload))

    def test_progress_is_throttled_and_100_percent_does_not_complete(self):
        for percent in range(101):
            self.progress(percent)
        self.assertEqual(len(self.output), 5)
        for line, percent in zip(self.output, (0, 25, 50, 75, 100)):
            self.assertIn(f"({percent}%)", line)
            self.assertIn("slides.pdf [abc] to Minh", line)
        self.assertEqual(len(self.ui._transfer_progress), 1)
        self.assertNotIn("Finished", "\n".join(self.output))

    def test_completion_is_once_releases_progress_and_ignores_late_events(self):
        self.progress(100)
        self.progress(100, status="completed")
        self.progress(100, status="completed")
        self.progress(75)
        self.assertEqual(len(self.output), 2)
        self.assertIn("Finished sending", self.output[-1])
        self.assertIn("sent to socket", self.output[-1])
        self.assertEqual(self.ui._transfer_progress, {})

    def test_error_identifies_file_and_peer_and_releases_state(self):
        self.progress(25)
        error = Event("FILE_ERROR", {"peer_id": "minh", "transfer_id": "abc", "message": "Connection lost"})
        self.ui.handle_event(error)
        self.ui.handle_event(error)
        self.progress(100, status="completed")
        self.assertEqual(len(self.output), 2)
        self.assertIn("slides.pdf [abc] (Minh): Connection lost", self.output[-1])
        self.assertEqual(self.ui._transfer_progress, {})

    def test_concurrent_transfers_and_receiving_are_independent(self):
        self.progress(25)
        self.progress(25, transfer_id="def", direction="incoming", status="receiving")
        self.progress(25, peer_id="huy")
        self.assertEqual(len(self.ui._transfer_progress), 3)
        self.assertIn("Receiving", self.output[1])
        self.progress(100, transfer_id="def", direction="incoming", status="completed", saved_path="downloads/slides.pdf")
        self.assertIn("saved to downloads/slides.pdf", self.output[-1])
        self.assertEqual(len(self.ui._transfer_progress), 2)

    def test_empty_file_waits_for_completion_status(self):
        self.progress(100, total=0, transferred=0)
        self.assertEqual(len(self.ui._transfer_progress), 1)
        self.progress(100, total=0, transferred=0, status="completed")
        self.assertEqual(self.ui._transfer_progress, {})

    def test_late_duplicate_after_many_other_completions_is_ignored(self):
        for number in range(300):
            self.progress(100, transfer_id=str(number), status="completed")
        self.progress(100, transfer_id="0", status="completed")
        self.assertEqual(len(self.output), 300)
        self.assertEqual(self.ui._transfer_progress, {})


class TransferSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source_dir = self.root / "originals"
        self.source_dir.mkdir()
        self.source = self.source_dir / "course slides.pdf"
        self.source.write_bytes(b"original contents")
        self.sentinel = self.source_dir / "neighbor.txt"
        self.sentinel.write_bytes(b"keep neighbor")
        with patch("main.ChatTransport"), patch("main.FileTransferService"):
            self.app = P2PApplication("Local", 0, 0, 0, ui="cli")
        self.app.file_service = FileTransferService(self.app.transport, str(self.root / "downloads"), self.app.route_event)
        self.addCleanup(self.app.stop)
        self.app.transport.send_packet.return_value = True
        self.app.transport.is_connected.return_value = True
        self.app.discovery._handle_presence(encode_udp_presence("minh", "Minh", 5002, "online"), "127.0.0.1")
        self.app.active_peer_id = "minh"
        self.ui = TerminalUI(self.app)
        self.output = []
        self.ui.show_message = self.output.append
        self.app.set_event_handler(self.ui.handle_event)

    def assert_originals_survive(self):
        self.assertTrue(self.source_dir.is_dir())
        self.assertEqual(self.source.read_bytes(), b"original contents")
        self.assertEqual(self.sentinel.read_bytes(), b"keep neighbor")

    def finish(self):
        for worker in list(self.app.file_service._workers):
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())

    def test_cli_success_preserves_source_and_neighbors(self):
        self.ui.handle_command(f'/send "{self.source}"')
        self.finish()
        self.assert_originals_survive()
        self.assertIn("Finished sending", self.output[-1])

    def test_start_chunk_and_end_failures_preserve_originals(self):
        for failure in ("FILE_START", "FILE_CHUNK", "FILE_END"):
            with self.subTest(failure=failure):
                self.output.clear()
                self.app.transport.send_packet.side_effect = lambda pid, kind, meta, **kw: kind != failure
                self.ui.handle_command(f"/send {self.source}")
                self.finish()
                self.assert_originals_survive()
                self.assertIn("[File error]", self.output[-1])
                self.assertNotIn("Finished sending", "\n".join(self.output))
                self.assertEqual(self.ui._transfer_progress, {})

    def test_shutdown_cancellation_preserves_originals(self):
        def send(peer_id, kind, meta, **kwargs):
            if kind == "FILE_START":
                self.app.file_service._stopping.set()
            return True

        self.app.transport.send_packet.side_effect = send
        self.ui.handle_command(f"/send {self.source}")
        self.finish()
        self.assert_originals_survive()
        self.assertIn("[File error]", self.output[-1])
        self.assertTrue(any(call.args[1] == "FILE_CANCEL" for call in self.app.transport.send_packet.call_args_list))

    def test_file_becomes_unreadable_after_validation(self):
        for error in (FileNotFoundError("File disappeared"), PermissionError("Access denied")):
            with self.subTest(error=error), patch("core.file_transfer.open", side_effect=error):
                self.ui.handle_command(f"/send {self.source}")
                self.finish()
                self.assertIn(str(error), self.output[-1])
                self.assert_originals_survive()

    def test_stat_race_and_worker_start_failure_are_reported(self):
        for target, error in (("core.file_transfer.os.path.getsize", FileNotFoundError("File disappeared")),
                              ("core.file_transfer.threading.Thread.start", RuntimeError("Cannot start worker"))):
            with self.subTest(target=target), patch(target, side_effect=error):
                self.ui.handle_command(f"/send {self.source}")
                self.assertIn(str(error), self.output[-1])
                self.assert_originals_survive()

    def test_source_disappears_before_worker_opens_it(self):
        def send(peer_id, kind, meta, **kwargs):
            if kind == "FILE_START":
                self.source.unlink()
            return True

        self.app.transport.send_packet.side_effect = send
        self.ui.handle_command(f"/send {self.source}")
        self.finish()
        self.assertIn("[File error]", self.output[-1])
        self.assertEqual(self.ui._transfer_progress, {})
        self.assertTrue(self.source_dir.is_dir())
        self.assertEqual(self.sentinel.read_bytes(), b"keep neighbor")

    def test_file_packets_are_consumed_without_forwarding_binary_to_interfaces(self):
        handler = Mock()
        self.app.set_event_handler(handler)
        packet = Event("FILE_PACKET_RECEIVED", {
            "peer_id": "minh", "pkt_type": "FILE_CHUNK", "meta": {"transfer_id": "unknown"},
            "binary_data": b"contents",
        })
        self.app.route_event(packet)
        handler.assert_not_called()

    def test_unavailable_peer_is_rejected_before_starting_worker(self):
        for peer_id, connected in (("missing", True), ("minh", False)):
            self.app.transport.is_connected.return_value = connected
            self.assertFalse(self.app.send_file(peer_id, str(self.source))["ok"])
        self.app.discovery._handle_presence(encode_udp_presence("minh", "Minh", 5002, "online"), "127.0.0.1")
        with patch.object(self.app.discovery, "get_peer", return_value=Peer("minh", "Minh", "127.0.0.1", 5002, "offline")):
            self.assertFalse(self.app.send_file("minh", str(self.source))["ok"])
        self.assertEqual(self.app.file_service._workers, [])

    def test_switching_conversations_does_not_redirect_transfer(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def send(peer_id, kind, meta, **kwargs):
            if kind == "FILE_START":
                entered.set()
                if not release.wait(3):
                    return False
            return True

        self.app.transport.send_packet.side_effect = send
        self.ui.handle_command(f"/send {self.source}")
        self.assertTrue(entered.wait(2))
        self.app.discovery._handle_presence(encode_udp_presence("huy", "Huy", 5003, "online"), "127.0.0.1")
        self.ui.handle_command("/chat Huy")
        self.ui.handle_command("Chat during transfer")
        self.ui.handle_command("/help")
        self.assertEqual(self.app.active_peer_id, "huy")
        release.set()
        self.finish()
        for call in self.app.transport.send_packet.call_args_list:
            self.assertEqual(call.args[0], "huy" if call.args[1] == "MSG" else "minh")
        self.assert_originals_survive()

    def test_empty_file_completes(self):
        path = self.source_dir / "empty.bin"
        path.touch()
        self.ui.handle_command(f"/send {path}")
        self.finish()
        self.assertIn("Finished sending", self.output[-1])
        self.assertTrue(path.exists())
        self.assert_originals_survive()

    def test_web_owned_upload_cleanup_on_success_and_failure(self):
        for succeeds in (True, False):
            with self.subTest(succeeds=succeeds):
                upload_dir = self.root / "p2p_upload_test"
                upload_dir.mkdir()
                upload = upload_dir / "upload.bin"
                upload.write_bytes(b"temporary")
                self.app.transport.send_packet.return_value = succeeds
                self.assertTrue(self.app.send_file("minh", str(upload), cleanup_after=True)["ok"])
                self.finish()
                self.assertFalse(upload.exists())
                self.assertFalse(upload_dir.exists())
                self.assert_originals_survive()

    def test_cleanup_cannot_remove_neighboring_files(self):
        self.assertTrue(self.app.send_file("minh", str(self.source), cleanup_after=True)["ok"])
        self.finish()
        self.assertFalse(self.source.exists())
        self.assertTrue(self.source_dir.is_dir())
        self.assertEqual(self.sentinel.read_bytes(), b"keep neighbor")


class WebUploadOwnershipTests(unittest.TestCase):
    def test_http_upload_explicitly_owns_cleanup_and_cleans_rejected_uploads(self):
        for outcome in ("accepted", "rejected", "exception"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                sentinel = Path(directory) / "neighbor.txt"
                sentinel.write_text("keep", encoding="utf-8")
                upload_dir = Path(directory) / "upload"
                upload_dir.mkdir()
                observed = []

                def send(peer_id, path, *, cleanup_after):
                    observed.append((peer_id, Path(path).read_bytes(), cleanup_after))
                    if outcome == "exception":
                        raise OSError("Cannot start")
                    return {"ok": outcome == "accepted"}

                server = WebAppServer("127.0.0.1", 0, {"send_file": send})
                server.start()
                try:
                    connection = http.client.HTTPConnection("127.0.0.1", server._httpd.server_address[1], timeout=3)
                    try:
                        with patch("web.web_app.tempfile.mkdtemp", return_value=str(upload_dir)):
                            connection.request("POST", "/api/file/send", b"upload contents",
                                               {"X-Peer-Id": "minh", "X-Filename": "slides.pdf"})
                            response = json.loads(connection.getresponse().read())
                    finally:
                        connection.close()
                finally:
                    server.stop()
                self.assertEqual(observed, [("minh", b"upload contents", True)])
                self.assertEqual(response["ok"], outcome == "accepted")
                self.assertEqual(upload_dir.exists(), outcome == "accepted")
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")


class TerminalInputTransferTests(unittest.IsolatedAsyncioTestCase):
    async def test_incoming_message_and_transfer_preserve_partially_typed_text_and_cursor(self):
        app = Mock()
        app.discovery.get_peer.return_value = None
        ui = TerminalUI(app)
        with create_pipe_input() as pipe:
            with create_app_session(input=pipe, output=DummyOutput()), patch_stdout():
                session = PromptSession()
                task = asyncio.create_task(session.prompt_async("> "))
                try:
                    pipe.send_text("Did you receive it?")
                    for _ in range(100):
                        if session.default_buffer.text == "Did you receive it?":
                            break
                        await asyncio.sleep(0.01)
                    session.default_buffer.cursor_position = 7
                    ui.handle_event(Event("MSG_RECEIVED", {
                        "peer_id": "minh", "text": "Incoming while typing", "is_active": True,
                    }))
                    await asyncio.sleep(0.3)
                    self.assertEqual(session.default_buffer.text, "Did you receive it?")
                    self.assertEqual(session.default_buffer.cursor_position, 7)
                    ui.handle_event(Event("FILE_PROGRESS", {
                        "peer_id": "minh", "transfer_id": "abc", "filename": "slides.pdf",
                        "direction": "outgoing", "percent": 25, "status": "sending",
                    }))
                    await asyncio.sleep(0.3)
                    self.assertEqual(session.default_buffer.text, "Did you receive it?")
                    self.assertEqual(session.default_buffer.cursor_position, 7)
                    pipe.send_text("\r")
                    self.assertEqual(await asyncio.wait_for(task, 3), "Did you receive it?")
                finally:
                    if not task.done():
                        task.cancel()
                        try:
                            await task
                        except asyncio.CancelledError:
                            pass


class TwoApplicationTransferTests(unittest.TestCase):
    def test_loopback_contents_and_chat_during_transfer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            apps = []
            events = [[], []]
            changed = threading.Condition()
            release = threading.Event()
            blocked = threading.Event()
            source = root / "source" / "slides.bin"
            source.parent.mkdir()
            contents = bytes(range(256)) * 1024
            source.write_bytes(contents)
            sentinel = source.parent / "neighbor.txt"
            sentinel.write_bytes(b"keep")
            try:
                for index, name in enumerate(("Quan", "Minh")):
                    with patch("main.FileTransferService"):
                        app = P2PApplication(name, 0, 0, 0, ui="cli")
                    apps.append(app)
                    app.file_service = FileTransferService(app.transport, str(root / name), app.route_event)
                    ui = TerminalUI(app)
                    ui.show_message = Mock()

                    def handle(event, index=index, ui=ui):
                        ui.handle_event(event)
                        with changed:
                            events[index].append(event)
                            changed.notify_all()

                    app.set_event_handler(handle)
                    app.transport.start()
                    app.tcp_port = app.transport._server_sock.getsockname()[1]
                sender, receiver = apps
                for local, remote in ((sender, receiver), (receiver, sender)):
                    local.discovery._handle_presence(
                        encode_udp_presence(remote.peer_id, remote.name, remote.tcp_port, "online"), "127.0.0.1")
                self.assertTrue(sender.select_peer(receiver.peer_id)["ok"])
                with changed:
                    self.assertTrue(changed.wait_for(lambda: receiver.transport.is_connected(sender.peer_id), timeout=3))
                self.assertTrue(receiver.select_peer(sender.peer_id)["ok"])
                send_packet = sender.transport.send_packet

                def paused_send(peer_id, kind, meta, **kwargs):
                    result = send_packet(peer_id, kind, meta, **kwargs)
                    if kind == "FILE_CHUNK" and not blocked.is_set():
                        blocked.set()
                        if not release.wait(3):
                            raise TimeoutError("Transfer was not released")
                    return result

                def has_event(index, kind, **fields):
                    return any(event.type == kind and all(event.payload.get(k) == v for k, v in fields.items())
                               for event in events[index])

                with patch.object(sender.transport, "send_packet", side_effect=paused_send):
                    ui = TerminalUI(sender)
                    ui.show_message = Mock()
                    self.assertTrue(ui.handle_command(f'/send "{source}"'))
                    self.assertTrue(blocked.wait(3))
                    self.assertTrue(any(worker.is_alive() for worker in sender.file_service._workers))
                    self.assertTrue(ui.handle_command("Message during transfer"))
                    self.assertTrue(receiver.send_message(sender.peer_id, "Reply during transfer")["ok"])
                    with changed:
                        self.assertTrue(changed.wait_for(
                            lambda: has_event(1, "MSG_RECEIVED", text="Message during transfer")
                            and has_event(0, "MSG_RECEIVED", text="Reply during transfer"), timeout=3))
                        self.assertFalse(has_event(1, "FILE_PROGRESS", status="completed"))
                    release.set()
                    with changed:
                        self.assertTrue(changed.wait_for(
                            lambda: has_event(0, "FILE_PROGRESS", status="completed")
                            and has_event(1, "FILE_PROGRESS", status="completed"), timeout=3))
                self.assertEqual((root / "Minh" / source.name).read_bytes(), contents)
                self.assertEqual(source.read_bytes(), contents)
                self.assertEqual(sentinel.read_bytes(), b"keep")
                self.assertFalse(any(event.type == "FILE_ERROR" for stream in events for event in stream))
            finally:
                release.set()
                for app in apps:
                    app.stop()


if __name__ == "__main__":
    unittest.main()
