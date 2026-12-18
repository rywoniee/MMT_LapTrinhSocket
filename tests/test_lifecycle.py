import contextlib
import http.client
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from core.chat import ChatTransport
from core.discovery import DiscoveryService
from core.file_transfer import FileTransferService
from main import P2PApplication
from core.models import Event
from core.protocol import encode_tcp_packet, recv_tcp_packet
from web.web_app import WebAppServer


class ApplicationLifecycleTests(unittest.TestCase):
    def make_app(self, ui="web"):
        with patch("main.ChatTransport"), patch("main.DiscoveryService"), \
                patch("main.FileTransferService"), patch("main.WebAppServer"):
            return P2PApplication("Quan", 5001, 9999, 8001, ui=ui)

    def test_web_handler_is_registered_before_services_start(self):
        app = self.make_app()
        event = Event("PEER_ONLINE", {"peer": {"name": "Minh"}})
        app.transport.start.side_effect = lambda: app.route_event(event)
        with contextlib.redirect_stdout(io.StringIO()):
            app.start()
        app.web_app.push_event.assert_called_once_with(event)
        app.web_app.start.assert_called_once_with()
        app.stop()

    def test_cleanup_is_idempotent_and_detaches_handler(self):
        app = self.make_app()
        app.stop()
        app.stop()
        for service in (app.web_app, app.discovery, app.transport, app.file_service):
            service.stop.assert_called_once_with()
        app.route_event(Event("AFTER_SHUTDOWN"))
        app.web_app.push_event.assert_not_called()

    def test_partial_startup_failure_cleans_all_services_once(self):
        for service_name in ("transport", "discovery", "web_app"):
            with self.subTest(service=service_name):
                app = self.make_app()
                getattr(app, service_name).start.side_effect = OSError("port unavailable")
                with self.assertRaisesRegex(OSError, "port unavailable"):
                    app.start()
                app.stop()
                for service in (app.web_app, app.discovery, app.transport, app.file_service):
                    service.stop.assert_called_once_with()


class WorkerShutdownTests(unittest.TestCase):
    def test_tcp_shutdown_unblocks_unidentified_and_connected_receivers(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                received = threading.Event()
                waiting = threading.Event()
                events = []

                def callback(event):
                    events.append(event)
                    if event.type == "MSG_RECEIVED":
                        received.set()

                def receive(sock):
                    waiting.set()
                    return recv_tcp_packet(sock)

                transport = ChatTransport("local", "Local", 0, callback)
                with patch("core.chat.recv_tcp_packet", side_effect=receive):
                    transport.start()
                    self.addCleanup(transport.stop)
                    with socket.create_connection(("127.0.0.1", transport._server_sock.getsockname()[1]), timeout=2) as remote:
                        self.assertTrue(waiting.wait(2), "receiver did not start")
                        if identified:
                            remote.sendall(encode_tcp_packet("HELLO", {"peer_id": "minh"}))
                            self.assertEqual(recv_tcp_packet(remote)[0], "HELLO_ACK")
                            remote.sendall(encode_tcp_packet("MSG", {}, b"Hello"))
                            self.assertTrue(received.wait(2), "message was not delivered")
                        workers = [transport._accept_thread] + list(transport._workers)
                        transport.stop()
                        if identified:
                            self.assertEqual(recv_tcp_packet(remote)[0], "BYE")
                    self.assertTrue(all(not worker.is_alive() for worker in workers))
                    self.assertEqual(transport._connections, {})
                    self.assertEqual(transport._sockets, set())
                    if identified:
                        self.assertEqual([event.type for event in events], ["PEER_CONNECTED", "MSG_RECEIVED", "PEER_DISCONNECTED"])

    def test_old_receiver_does_not_disconnect_replacement_socket(self):
        transport = ChatTransport("local", "Local", 0)
        transport._running = True
        old, old_remote = socket.socketpair()
        new, new_remote = socket.socketpair()
        self.addCleanup(old_remote.close)
        self.addCleanup(new_remote.close)
        self.addCleanup(transport.stop)
        transport._track_socket(old)
        transport._register_connection("minh", old, is_outgoing=True)
        transport._track_socket(new)
        transport._register_connection("minh", new, is_outgoing=False)
        transport._client_recv_loop(old, "minh")
        self.assertTrue(transport.is_connected("minh"))
        self.assertIs(transport._connections["minh"], new)

    def test_discovery_shutdown_joins_workers(self):
        service = DiscoveryService("local", "Local", 5001, udp_port=0)
        service.broadcast_now = Mock()
        service.start()
        self.addCleanup(service.stop)
        workers = list(service._threads)
        service.stop()
        service.stop()
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertIsNone(service._sock)

    def test_file_shutdown_closes_and_removes_incomplete_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            service = FileTransferService(Mock(), directory)
            service.handle_file_packet("minh", "FILE_START", {"transfer_id": "abc", "filename": "test.txt", "file_size": 10}, b"")
            incoming = service._incoming["abc"]
            service.stop()
            service.stop()
            self.assertTrue(incoming["fh"].closed)
            self.assertFalse(os.path.exists(incoming["part_path"]))
            self.assertEqual(service._incoming, {})
            self.assertIsNone(service.send_file_async("minh", __file__))

    def test_blocked_file_sender_exits_when_transport_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "large.bin")
            with open(path, "wb") as output:
                output.truncate(4 * 1024 * 1024)
            local, remote = socket.socketpair()
            self.addCleanup(remote.close)
            local.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            transport = ChatTransport("local", "Local", 0)
            transport._running = True
            transport._track_socket(local)
            transport._register_connection("minh", local, is_outgoing=True)
            started = threading.Event()
            service = FileTransferService(transport, directory, lambda event: started.set())
            self.addCleanup(service.stop)
            self.addCleanup(transport.stop)
            service.send_file_async("minh", path)
            self.assertTrue(started.wait(2), "file sender did not start")
            workers = list(service._workers)
            transport.stop()
            service.stop()
            self.assertTrue(all(not worker.is_alive() for worker in workers))


class WebCompatibilityTests(unittest.TestCase):
    def test_http_state_events_and_shutdown(self):
        leave = Mock(return_value={"ok": True})
        server = WebAppServer("127.0.0.1", 0, {
            "get_state": lambda: {"me": {"name": "Quan"}},
            "leave_chat": leave,
        })
        registered = threading.Event()

        class Clients(list):
            def append(self, item):
                super().append(item)
                registered.set()

        server._sse_clients = Clients()
        server.start()
        self.addCleanup(server.stop)
        port = server._httpd.server_address[1]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/state")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["me"]["name"], "Quan")
        connection.request("GET", "/")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn(b"<html", response.read().lower())

        connection.request("POST", "/api/chat/leave", body=json.dumps({"peer_id": "minh"}))
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertTrue(json.loads(response.read())["ok"])
        leave.assert_called_once_with("minh")

        connection.request("GET", "/api/events")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertTrue(registered.wait(2))
        server.push_event(Event("STATUS_CHANGED", {"status": "away"}))
        event = json.loads(response.readline().decode().removeprefix("data: "))
        self.assertEqual(event["type"], "STATUS_CHANGED")
        thread = server._server_thread
        server.stop()
        server.stop()
        self.assertFalse(thread.is_alive())
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)


if __name__ == "__main__":
    unittest.main()
