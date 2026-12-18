import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from cli import TerminalUI
from core.discovery import DiscoveryService
from core.file_transfer import FileTransferService
from core.models import Peer
from main import P2PApplication
from core.protocol import encode_udp_presence


BROADCAST = os.environ.get("SOCKET_TEST_BCAST", "255.255.255.255")
ROOT = Path(__file__).resolve().parents[1]


def unused_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def shared_broadcast_port():
    """Check OS broadcast fan-out independently of the discovery implementation."""
    with ExitStack() as stack:
        listeners = []
        port = 0
        for _ in range(3):
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", port))
            port = sock.getsockname()[1]
            sock.settimeout(1)
            listeners.append(sock)
        sender = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sender.sendto(b"socket-regression-probe", (BROADCAST, port))
        for sock in listeners:
            if sock.recvfrom(1024)[0] != b"socket-regression-probe":
                raise OSError("Unexpected broadcast probe response")
    return port


class AutomaticDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.broadcast_error = None
        try:
            cls.udp_port = shared_broadcast_port()
        except OSError as exc:
            cls.broadcast_error = (
                f"OS cannot deliver {BROADCAST} to three shared UDP listeners: {exc}; "
                "repeat the documented LAN checklist on separate computers")

    def setUp(self):
        if self.broadcast_error:
            self.skipTest(self.broadcast_error)
        self.changed = threading.Condition()
        self.services = []
        self.events = {}

    def start_peer(self, peer_id, name=None):
        events = []
        self.events[peer_id] = events

        def handle(event):
            with self.changed:
                events.append(event)
                self.changed.notify_all()

        service = DiscoveryService(peer_id, name or peer_id, 5101 + len(self.services),
                                   udp_port=self.udp_port, bcast=BROADCAST, event_callback=handle)
        self.addCleanup(self.stop_peer, service)
        self.services.append(service)
        service.start()
        return service

    def stop_peer(self, service):
        workers = list(service._threads)
        service.stop()
        self.assertTrue(all(not worker.is_alive() for worker in workers))

    def wait_for(self, predicate, timeout=8):
        with self.changed:
            self.assertTrue(self.changed.wait_for(predicate, timeout), "UDP state did not converge")

    def assert_discovered(self, services):
        expected = {service.my_peer_id for service in services}
        self.wait_for(lambda: all(
            {peer.peer_id for peer in service.get_peers()} == expected - {service.my_peer_id}
            for service in services))

    def test_two_peers_discover_automatically(self):
        self.assert_discovered([self.start_peer("Alpha"), self.start_peer("Beta")])

    def test_three_peers_status_quiet_broadcasts_timeout_and_restart(self):
        first, second, third = [self.start_peer(name) for name in ("Alpha", "Beta", "Gamma")]
        self.assert_discovered([first, second, third])
        third.set_status("away")
        self.wait_for(lambda: all(service.get_peer("Gamma").status == "away"
                                 for service in (first, second)))
        with self.changed:
            counts = {name: len(events) for name, events in self.events.items()}
            self.assertFalse(self.changed.wait_for(
                lambda: any(len(self.events[name]) != count for name, count in counts.items()), 3.3),
                "Unchanged periodic presence emitted another transition")
        self.stop_peer(third)
        self.wait_for(lambda: all(service.get_peer("Gamma").status == "offline"
                                 for service in (first, second)), timeout=12)
        for service in (first, second):
            self.assertNotIn("Gamma", {peer.peer_id for peer in service.get_peers()})
            offline = [event for event in self.events[service.my_peer_id]
                       if event.type == "PEER_OFFLINE" and event.payload["peer"]["peer_id"] == "Gamma"]
            self.assertEqual(len(offline), 1)
        restarted = self.start_peer("Gamma-restarted", name="Gamma")
        self.assert_discovered([first, second, restarted])
        for service in (first, second):
            online = [event for event in self.events[service.my_peer_id]
                      if event.type == "PEER_ONLINE"
                      and event.payload["peer"]["peer_id"] == "Gamma-restarted"]
            self.assertEqual(len(online), 1)


class LoopbackRegressionTests(unittest.TestCase):
    def test_tcp_handshake_registers_peers_without_udp(self):
        changed = threading.Condition()

        def handle(_event):
            with changed:
                changed.notify_all()

        with patch("main.FileTransferService"):
            sender = P2PApplication("Sender", 0, 0, 0, ui="cli")
            receiver = P2PApplication("Receiver", 0, 0, 0, ui="cli")
        for app in (sender, receiver):
            app.set_event_handler(handle)
            self.addCleanup(app.stop)
            app.transport.start()

        self.assertTrue(sender.transport.connect_to_peer(Peer(
            receiver.peer_id, "Stale name", "127.0.0.1", receiver.transport.tcp_port
        )))
        with changed:
            self.assertTrue(changed.wait_for(lambda: sender.discovery.get_peer(receiver.peer_id) is not None, 3))

        for app, other in ((sender, receiver), (receiver, sender)):
            peer = app.discovery.get_peer(other.peer_id)
            self.assertEqual((peer.name, peer.ip, peer.tcp_port, peer.connected),
                             (other.name, "127.0.0.1", other.transport.tcp_port, True))
            self.assertEqual(len(app.messages[other.peer_id]), 1)

        incoming = receiver.discovery.get_peer(sender.peer_id)
        with patch("core.discovery.time.monotonic", return_value=incoming.last_seen + 11):
            receiver.discovery._expire_peers()
            self.assertEqual(receiver.discovery.get_peer(sender.peer_id).status, "online")

    def test_real_udp_listener_survives_malformed_datagrams(self):
        received = threading.Event()
        events = []

        def handle(event):
            events.append(event)
            received.set()

        service = DiscoveryService("local", "Local", 5101, udp_port=unused_port(socket.SOCK_DGRAM),
                                   bcast="127.0.0.1", event_callback=handle)
        self.addCleanup(service.stop)
        service.start()
        address = ("127.0.0.1", service._sock.getsockname()[1])
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for packet in (b"\xff", b"", b"garbage", b"HELLO|bad|Peer|99999|online",
                           b"HELLO|bad|Peer|5102|busy", b"X" * 2048,
                           encode_udp_presence("valid", "Valid", 5102, "online")):
                sender.sendto(packet, address)
            self.assertTrue(received.wait(3), "Valid datagram after malformed input was not processed")
        self.assertEqual([event.type for event in events], ["PEER_ONLINE"])
        self.assertEqual([peer.peer_id for peer in service.get_peers()], ["valid"])
        self.assertTrue(next(worker for worker in service._threads if worker.name == "UDP-Listener").is_alive())

    def test_receive_disk_error_is_visible_and_same_connection_still_chats(self):
        with tempfile.TemporaryDirectory() as directory:
            apps = []
            changed = threading.Condition()
            events = []
            output = []
            try:
                for name in ("Sender", "Receiver"):
                    with patch("main.FileTransferService"):
                        app = P2PApplication(name, 0, 0, 0, ui="cli")
                    apps.append(app)
                    app.file_service = FileTransferService(
                        app.transport, str(Path(directory) / name), app.route_event)
                    app.transport.start()
                    app.tcp_port = app.transport._server_sock.getsockname()[1]
                sender, receiver = apps
                ui = TerminalUI(receiver)
                ui.show_message = output.append

                def handle(event):
                    ui.handle_event(event)
                    with changed:
                        events.append(event)
                        changed.notify_all()

                receiver.set_event_handler(handle)
                sender.discovery._handle_presence(encode_udp_presence(
                    receiver.peer_id, receiver.name, receiver.tcp_port, "online"), "127.0.0.1")
                self.assertTrue(sender.select_peer(receiver.peer_id)["ok"])
                with changed:
                    self.assertTrue(changed.wait_for(
                        lambda: receiver.transport.is_connected(sender.peer_id), 3))
                with patch("core.file_transfer.open", side_effect=PermissionError("Disposable disk error")):
                    self.assertTrue(sender.transport.send_packet(receiver.peer_id, "FILE_START", {
                        "transfer_id": "failed", "filename": "test.txt", "file_size": 3}))
                    with changed:
                        self.assertTrue(changed.wait_for(
                            lambda: any(event.type == "FILE_ERROR" for event in events), 3))
                self.assertIn("Disposable disk error", "\n".join(output))
                self.assertTrue(sender.send_message(receiver.peer_id, "Chat after receive error")["ok"])
                with changed:
                    self.assertTrue(changed.wait_for(
                        lambda: any(event.type == "MSG_RECEIVED" for event in events), 3))
                self.assertTrue(receiver.transport.is_connected(sender.peer_id))
                self.assertEqual(receiver.file_service._incoming, {})
            finally:
                for app in apps:
                    app.stop()


class CLIProcessTests(unittest.TestCase):
    def test_cli_process_with_scripted_terminal_quit_releases_workers_and_sockets(self):
        tcp_port = unused_port(socket.SOCK_STREAM)
        udp_port = unused_port(socket.SOCK_DGRAM)
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "cli.log"
            with log_path.open("wb") as log:
                process = subprocess.Popen([
                    sys.executable, "-B", "-X", "utf8", str(ROOT / "tests" / "cli_process_driver.py"), "--ui", "cli",
                    "--name", "ProcessTest", "--port", str(tcp_port), "--udp-port", str(udp_port),
                    "--bcast", "127.0.0.1"], cwd=directory, stdin=subprocess.PIPE,
                    stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline and process.poll() is None:
                        with socket.socket() as probe:
                            probe.settimeout(0.2)
                            if probe.connect_ex(("127.0.0.1", tcp_port)) == 0:
                                break
                        time.sleep(0.05)
                    else:
                        self.fail(f"CLI did not start: {log_path.read_text(encoding='utf-8')}")
                    process.communicate(b"/help\n/list\n/status away\n/nope\n/quit\n", timeout=10)
                    self.assertEqual(process.returncode, 0, log_path.read_text(encoding="utf-8"))
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    if process.stdin:
                        process.stdin.close()
            output = log_path.read_text(encoding="utf-8")
            for expected in ("Commands:", "No peers are currently available", "Status: away",
                             "Unknown command: /nope", "Goodbye!"):
                self.assertIn(expected, output)
            self.assertNotIn("Traceback", output)
            for kind, port in ((socket.SOCK_STREAM, tcp_port), (socket.SOCK_DGRAM, udp_port)):
                with socket.socket(socket.AF_INET, kind) as probe:
                    probe.bind(("0.0.0.0", port))


if __name__ == "__main__":
    unittest.main()
