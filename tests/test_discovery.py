import contextlib
import io
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import Mock, call, patch

from discovery import DiscoveryService
from main import P2PApplication, main
from models import Event
from protocol import encode_udp_presence


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        clock_patch = patch("discovery.time.monotonic", return_value=100.0)
        self.clock = clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.events = []
        self.discovery = DiscoveryService("local", "Local", 5001, event_callback=self.events.append)

    def announce(self, peer_id="minh", status="online", name="Minh", ip="127.0.0.2", port=5002):
        self.discovery._handle_presence(encode_udp_presence(peer_id, name, port, status), ip)

    def event_types(self):
        return [event.type for event in self.events]

    def test_new_online_peer_appears(self):
        self.announce()

        peers = self.discovery.get_peers()
        self.assertEqual(len(peers), 1)
        self.assertEqual(peers[0].peer_id, "minh")
        self.assertEqual(peers[0].status, "online")
        self.assertEqual(peers[0].last_seen, 100.0)
        self.assertEqual(self.event_types(), ["PEER_ONLINE"])
        self.assertEqual(self.events[0].payload, {"peer": peers[0].to_dict()})

    def test_away_peer_appears(self):
        self.announce(status="away")
        self.assertEqual(self.discovery.get_peers()[0].status, "away")
        self.assertEqual(self.event_types(), ["PEER_ONLINE"])

    def test_peer_remains_live_just_before_timeout(self):
        self.announce()
        self.clock.return_value = 109.999
        self.discovery._expire_peers()
        self.assertEqual(len(self.discovery.get_peers()), 1)
        self.assertEqual(self.event_types(), ["PEER_ONLINE"])

    def test_peer_expires_at_timeout_boundary(self):
        for status in ("online", "away"):
            with self.subTest(status=status):
                self.announce(peer_id=status, status=status)
        self.discovery.mark_peer_connected("online", True)
        self.clock.return_value = 110.0

        self.discovery._expire_peers()

        self.assertEqual(self.discovery.get_peers(), [])
        for peer_id in ("online", "away"):
            peer = self.discovery.get_peer(peer_id)
            self.assertEqual(peer.status, "offline")
            self.assertFalse(peer.connected)
        self.assertEqual(self.event_types().count("PEER_OFFLINE"), 2)
        self.assertEqual(self.events[-1].payload["peer"]["status"], "offline")

    def test_announcement_refreshes_timeout(self):
        self.announce()
        self.clock.return_value = 109.0
        self.announce()
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peer("minh").last_seen, 109.0)
        self.assertEqual(len(self.discovery.get_peers()), 1)
        self.clock.return_value = 119.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peers(), [])

    def test_repeated_timeout_checks_emit_one_offline_event(self):
        self.announce()
        for now in (110.0, 111.0, 200.0):
            self.clock.return_value = now
            self.discovery._expire_peers()
        self.assertEqual(self.event_types(), ["PEER_ONLINE", "PEER_OFFLINE"])

    def test_repeated_announcements_emit_one_online_event(self):
        for now in (100.0, 103.0, 106.0):
            self.clock.return_value = now
            self.announce()
        self.announce(status="away")
        self.assertEqual(self.event_types(), ["PEER_ONLINE", "PEER_UPDATED"])

    def test_unchanged_announcement_only_refreshes_last_seen(self):
        self.announce()
        original = self.discovery.get_peer("minh").to_dict()
        self.events.clear()
        self.clock.return_value = 103.0

        self.announce()

        self.assertEqual(self.discovery.get_peer("minh").to_dict(), {**original, "last_seen": 103.0})
        self.assertEqual(self.events, [])

    def test_each_visible_detail_change_emits_one_update(self):
        for changes, expected in (
            ({"name": "Minh Nguyen"}, {"name": "Minh Nguyen"}),
            ({"port": 6002}, {"tcp_port": 6002}),
            ({"ip": "192.168.1.2"}, {"ip": "192.168.1.2"}),
            ({"status": "away"}, {"status": "away"}),
        ):
            with self.subTest(changes=changes):
                self.announce()
                self.discovery.increment_unread("minh")
                self.discovery.mark_peer_connected("minh", True)
                original = self.discovery.get_peer("minh").to_dict()
                self.events.clear()
                self.clock.return_value += 1.0

                self.announce(**changes)

                peer = self.discovery.get_peer("minh").to_dict()
                self.assertEqual(peer, {**original, **expected, "last_seen": self.clock.return_value})
                self.assertEqual(self.event_types(), ["PEER_UPDATED"])
                self.assertEqual(self.events[0].payload, {"peer": peer})

    def test_multiple_changes_emit_one_update(self):
        self.announce()
        self.events.clear()

        self.announce(name="Renamed", port=6002, ip="192.168.1.2", status="away")

        self.assertEqual(self.event_types(), ["PEER_UPDATED"])
        peer = self.events[0].payload["peer"]
        self.assertEqual((peer["name"], peer["tcp_port"], peer["ip"], peer["status"]),
                         ("Renamed", 6002, "192.168.1.2", "away"))

    def test_returning_peer_restores_announced_status_and_details(self):
        for status in ("online", "away"):
            with self.subTest(status=status):
                self.announce(peer_id=status)
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        self.events.clear()
        self.clock.return_value = 111.0

        for status in ("online", "away"):
            with self.subTest(status=status):
                self.announce(peer_id=status, status=status, name="Minh Nguyen", ip="127.0.0.3", port=6002)
                self.announce(peer_id=status, status=status, name="Minh Nguyen", ip="127.0.0.3", port=6002)
                peer = self.discovery.get_peer(status)
                self.assertEqual(
                    (peer.peer_id, peer.status, peer.name, peer.ip, peer.tcp_port, peer.last_seen),
                    (status, status, "Minh Nguyen", "127.0.0.3", 6002, 111.0),
                )
        self.assertEqual(len(self.discovery.get_peers()), 2)
        self.assertEqual(self.event_types(), ["PEER_ONLINE", "PEER_ONLINE"])

    def test_getters_return_independent_snapshots(self):
        self.announce()
        original = self.discovery.get_peer("minh").to_dict()
        snapshots = self.discovery.get_peers()
        snapshots.append(snapshots[0])
        for peer in (snapshots[0], self.discovery.get_peer("minh")):
            peer.peer_id = "changed"
            peer.name = "Changed"
            peer.ip = "127.0.0.9"
            peer.tcp_port = 1
            peer.status = "offline"
            peer.last_seen = 0.0
            peer.connected = True
            peer.unread_count = 99
        self.events[0].payload["peer"]["name"] = "Changed event"
        self.assertEqual(self.discovery.get_peer("minh").to_dict(), original)
        self.assertEqual(len(self.discovery.get_peers()), 1)
        self.assertIsNone(self.discovery.get_peer("missing"))

    def test_old_snapshots_do_not_change_after_internal_updates(self):
        self.announce()
        snapshots = [self.discovery.get_peers()[0], self.discovery.get_peer("minh")]
        self.discovery.increment_unread("minh")
        self.discovery.mark_peer_connected("minh", True)
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        for peer in snapshots:
            self.assertEqual(peer.status, "online")
            self.assertEqual(peer.unread_count, 0)
            self.assertFalse(peer.connected)
        offline = self.discovery.get_peer("minh")
        offline.unread_count = 99
        self.assertEqual(self.discovery.get_peer("minh").unread_count, 1)

    def test_different_peers_expire_independently(self):
        self.announce()
        self.clock.return_value = 105.0
        self.announce(peer_id="lan", status="away")
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        self.assertEqual([peer.peer_id for peer in self.discovery.get_peers()], ["lan"])
        self.clock.return_value = 115.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peers(), [])
        expired_ids = [event.payload["peer"]["peer_id"] for event in self.events if event.type == "PEER_OFFLINE"]
        self.assertEqual(expired_ids, ["minh", "lan"])

    def test_configurable_timeout(self):
        self.discovery = DiscoveryService("local", "Local", 5001, peer_timeout=20.0)
        self.announce()
        self.clock.return_value = 119.999
        self.discovery._expire_peers()
        self.assertEqual(len(self.discovery.get_peers()), 1)
        self.clock.return_value = 120.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peers(), [])

    def test_timeout_loop_expires_on_first_poll_at_boundary(self):
        self.announce()
        self.discovery._running = True
        self.clock.return_value = 109.0

        def poll(interval):
            self.assertEqual(interval, 1.0)
            self.clock.return_value += interval
            self.discovery._running = False

        with patch("discovery.time.sleep", side_effect=poll) as sleep:
            self.discovery._timeout_loop()
        sleep.assert_called_once_with(1.0)
        self.assertEqual(self.discovery.get_peers(), [])
        self.assertEqual(self.event_types(), ["PEER_ONLINE", "PEER_OFFLINE"])

    def test_timeout_is_independent_of_wall_clock_changes(self):
        with patch("discovery.time.time", return_value=1000000.0) as wall_clock:
            self.announce()
            wall_clock.return_value = -1000000.0
            self.clock.return_value = 109.0
            self.discovery._expire_peers()
            self.assertEqual(len(self.discovery.get_peers()), 1)
            wall_clock.return_value = 9999999999.0
            self.announce()
            self.clock.return_value = 118.999
            self.discovery._expire_peers()
            self.assertEqual(len(self.discovery.get_peers()), 1)
            self.clock.return_value = 119.0
            self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peers(), [])

    def test_invalid_and_self_announcements_do_not_refresh_presence(self):
        self.announce()
        self.clock.return_value = 109.0
        self.discovery._handle_presence(b"HELLO|minh|Changed|5002|offline", "127.0.0.3")
        self.announce(peer_id="local")
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peers(), [])
        self.assertEqual(self.discovery.get_peer("minh").last_seen, 100.0)
        self.assertIsNone(self.discovery.get_peer("local"))

    def test_callbacks_can_read_and_update_peers_without_peer_lock(self):
        def callback(event):
            self.assertTrue(self.discovery._lock.acquire(blocking=False))
            self.discovery._lock.release()
            peer_id = event.payload["peer"]["peer_id"]
            self.discovery.get_peers()
            self.discovery.get_peer(peer_id)
            self.discovery.increment_unread(peer_id)

        self.discovery.event_callback = callback
        self.announce()
        self.clock.return_value = 110.0
        self.discovery._expire_peers()
        self.assertEqual(self.discovery.get_peer("minh").unread_count, 2)

    def test_concurrent_checks_emit_one_offline_event(self):
        self.announce()
        self.clock.return_value = 110.0
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.discovery._expire_peers(), range(12)))
        self.assertEqual(self.event_types(), ["PEER_ONLINE", "PEER_OFFLINE"])

    def test_concurrent_announcements_emit_one_online_event(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.announce(), range(12)))
        self.assertEqual(self.event_types(), ["PEER_ONLINE"])

    def test_concurrent_detail_changes_emit_one_update(self):
        self.announce()
        self.events.clear()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.announce(name="Renamed", port=6002), range(12)))
        self.assertEqual(self.event_types(), ["PEER_UPDATED"])

    def test_concurrent_announcement_and_timeout_leave_peer_fresh(self):
        self.announce()
        self.clock.return_value = 110.0
        barrier = threading.Barrier(2)

        def run(action):
            barrier.wait(timeout=2.0)
            action()

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(run, action) for action in (self.announce, self.discovery._expire_peers)]
            for task in tasks:
                task.result(timeout=2.0)
        self.assertEqual(self.discovery.get_peers()[0].last_seen, 110.0)
        self.assertEqual(self.discovery.get_peer("minh").status, "online")
        self.assertIn(self.event_types(), (["PEER_ONLINE"], ["PEER_ONLINE", "PEER_OFFLINE", "PEER_ONLINE"]))


class ApplicationPeerTests(unittest.TestCase):
    def test_live_peer_update_preserves_history_unread_and_selection(self):
        with patch("main.FileTransferService"), patch("main.WebAppServer"), patch("main.ChatTransport"):
            app = P2PApplication("Local", 5001, 9999, 8001)
        app.discovery._handle_presence(encode_udp_presence("minh", "Minh", 5002, "online"), "127.0.0.2")
        app.route_event(Event("MSG_RECEIVED", {"peer_id": "minh", "text": "Hello"}))
        history = deepcopy(app.get_state()["messages"]["minh"])
        app.active_peer_id = "minh"
        app.discovery.mark_peer_connected("minh", True)
        app.web_app.push_event.reset_mock()

        app.discovery._handle_presence(encode_udp_presence("minh", "Renamed", 6002, "away"), "192.168.1.2")

        state = app.get_state()
        self.assertEqual(state["messages"]["minh"], history)
        self.assertEqual(state["active_peer_id"], "minh")
        self.assertEqual(state["peers"][0]["unread_count"], 1)
        self.assertTrue(state["peers"][0]["connected"])
        app.web_app.push_event.assert_called_once()
        self.assertEqual(app.web_app.push_event.call_args.args[0].type, "PEER_UPDATED")

    def test_discovery_startup_failure_closes_udp_and_stops_tcp(self):
        with patch("main.FileTransferService"), patch("main.WebAppServer"), patch("main.ChatTransport"):
            app = P2PApplication("Local", 5001, 9999, 8001)
        with patch("discovery.socket.socket") as create_socket, patch("discovery.threading.Thread") as thread:
            create_socket.return_value.bind.side_effect = OSError("Address already in use")
            with self.assertLogs("discovery", level="ERROR") as logs, self.assertRaises(OSError):
                app.start()
        self.assertIn("bind", logs.output[0])
        create_socket.return_value.close.assert_called_once_with()
        app.transport.start.assert_called_once_with()
        app.transport.stop.assert_called_once_with()
        app.web_app.start.assert_not_called()
        thread.assert_not_called()

    def test_history_unread_and_selection_survive_expiration_and_return(self):
        with patch("main.FileTransferService"), patch("main.WebAppServer"), patch("main.ChatTransport"):
            app = P2PApplication("Local", 5001, 9999, 8001)
        packet = encode_udp_presence("minh", "Minh", 5002, "online")
        with patch("discovery.time.monotonic", return_value=100.0) as clock:
            app.discovery._handle_presence(packet, "127.0.0.2")
            app.route_event(Event("MSG_RECEIVED", {"peer_id": "minh", "text": "Hello"}))
            history = deepcopy(app.get_state()["messages"]["minh"])
            self.assertEqual(app.discovery.get_peer("minh").unread_count, 1)
            clock.return_value = 110.0
            app.discovery._expire_peers()
            state = app.get_state()
            self.assertEqual(state["peers"], [])
            self.assertEqual(state["messages"]["minh"], history)
            self.assertEqual(app.discovery.get_peer("minh").unread_count, 1)
            self.assertFalse(app.select_peer("minh")["ok"])
            app.route_event(Event("MSG_RECEIVED", {"peer_id": "minh", "text": "Still here"}))
            history = deepcopy(app.get_state()["messages"]["minh"])
            clock.return_value = 111.0
            app.discovery._handle_presence(packet, "127.0.0.3")
            state = app.get_state()
            self.assertEqual(state["messages"]["minh"], history)
            self.assertEqual(state["peers"][0]["unread_count"], 2)
            app.transport.is_connected.return_value = False

            def connect(peer):
                app.transport.is_connected.return_value = True
                return True

            app.transport.connect_to_peer.side_effect = connect
            self.assertEqual(app.select_peer("minh"), {"ok": True})
            self.assertEqual(app.discovery.get_peer("minh").unread_count, 0)
            self.assertEqual(app.active_peer_id, "minh")
            app.transport.connect_to_peer.assert_called_once()
            app.discovery.mark_peer_connected("minh", True)
            self.assertTrue(app.get_state()["peers"][0]["connected"])


class BroadcastTests(unittest.TestCase):
    def test_default_destination(self):
        discovery = DiscoveryService("local", "Local", 5001)
        discovery._sock = Mock()

        discovery.broadcast_now()

        discovery._sock.sendto.assert_called_once_with(
            encode_udp_presence("local", "Local", 5001, "online"), ("255.255.255.255", 9999)
        )

    def test_immediate_status_and_periodic_announcements_use_one_destination(self):
        for destination in ("127.255.255.255", "192.168.1.255", "192.168.1.127"):
            with self.subTest(destination=destination):
                discovery = DiscoveryService("local", "Local", 5001, udp_port=9998, bcast=destination)
                discovery._sock = Mock()
                discovery._running = True

                discovery.broadcast_now()
                discovery.set_status("away")
                with patch("discovery.time.sleep", side_effect=lambda _: setattr(discovery, "_running", False)) as sleep:
                    discovery._broadcast_loop()

                sleep.assert_called_once_with(3.0)
                online = encode_udp_presence("local", "Local", 5001, "online")
                away = encode_udp_presence("local", "Local", 5001, "away")
                self.assertEqual(discovery._sock.sendto.call_args_list, [
                    call(online, (destination, 9998)), call(away, (destination, 9998)), call(away, (destination, 9998))
                ])

    def test_send_failure_is_deduplicated_and_broadcaster_recovers(self):
        discovery = DiscoveryService("local", "Local", 5001, bcast="192.168.1.255")
        discovery._sock = Mock()
        error = OSError(10051, "Network is unreachable")
        discovery._sock.sendto.side_effect = [error, error, None, error, None]
        discovery._running = True

        def poll(_):
            if discovery._sock.sendto.call_count == 5:
                discovery._running = False

        with self.assertLogs("discovery", level="WARNING") as logs, patch("discovery.time.sleep", side_effect=poll):
            discovery._broadcast_loop()

        self.assertEqual(discovery._sock.sendto.call_count, 5)
        self.assertEqual(len(logs.output), 2)
        for message in logs.output:
            self.assertIn("send", message)
            self.assertIn("192.168.1.255:9999", message)
            self.assertIn(str(error), message)

    def test_send_during_shutdown_is_quiet(self):
        discovery = DiscoveryService("local", "Local", 5001)
        sock = Mock()
        discovery._sock = sock
        discovery._running = True

        def close_during_send(*_):
            discovery.stop()
            raise OSError("Socket closed")

        sock.sendto.side_effect = close_during_send
        with self.assertNoLogs("discovery"):
            discovery.broadcast_now()
            discovery.broadcast_now()
            discovery.stop()
        sock.close.assert_called_once_with()
        sock.sendto.assert_called_once()


class DiscoverySocketTests(unittest.TestCase):
    def test_timeouts_and_shutdown_are_quiet_and_listener_still_handles_packets(self):
        events = []
        discovery = DiscoveryService("local", "Local", 5001, event_callback=events.append)
        sock = Mock()
        discovery._sock = sock
        discovery._running = True

        def receive(_):
            if sock.recvfrom.call_count == 1:
                raise socket.timeout()
            if sock.recvfrom.call_count == 2:
                return encode_udp_presence("minh", "Minh", 5002, "online"), ("127.0.0.2", 9999)
            discovery.stop()
            raise OSError("Socket closed")

        sock.recvfrom.side_effect = receive
        with self.assertNoLogs("discovery"):
            discovery._listen_loop()
        self.assertEqual([event.type for event in events], ["PEER_ONLINE"])
        self.assertEqual(sock.recvfrom.call_count, 3)
        sock.close.assert_called_once_with()

    def test_unexpected_receive_error_is_reported(self):
        discovery = DiscoveryService("local", "Local", 5001)
        discovery._sock = Mock()
        discovery._running = True
        error = OSError(10050, "Network is down")
        discovery._sock.recvfrom.side_effect = error

        with self.assertLogs("discovery", level="ERROR") as logs:
            discovery._listen_loop()

        self.assertEqual(len(logs.output), 1)
        self.assertIn("receive", logs.output[0])
        self.assertIn("0.0.0.0:9999", logs.output[0])
        self.assertIn(str(error), logs.output[0])

    def test_fatal_startup_failures_report_operation_and_release_socket(self):
        for operation in ("create socket", "set SO_REUSEADDR", "set SO_BROADCAST", "bind", "set receive timeout"):
            with self.subTest(operation=operation):
                discovery = DiscoveryService("local", "Local", 5001)
                error = OSError(10013, "Permission denied")
                with patch("discovery.socket.socket") as create_socket, patch("discovery.threading.Thread") as thread:
                    sock = create_socket.return_value
                    if operation == "create socket":
                        create_socket.side_effect = error
                    elif operation.startswith("set SO_"):
                        option = getattr(socket, operation.removeprefix("set "))

                        def set_option(level, name, value):
                            if name == option:
                                raise error

                        sock.setsockopt.side_effect = set_option
                    elif operation == "bind":
                        sock.bind.side_effect = error
                    else:
                        sock.settimeout.side_effect = error

                    with self.assertLogs("discovery", level="ERROR") as logs, self.assertRaises(OSError) as raised:
                        discovery.start()

                    self.assertIs(raised.exception, error)
                    self.assertEqual(len(logs.output), 1)
                    self.assertIn(operation, logs.output[0])
                    self.assertIn("0.0.0.0:9999", logs.output[0])
                    self.assertIn(str(error), logs.output[0])
                    if operation == "create socket":
                        sock.close.assert_not_called()
                    else:
                        sock.close.assert_called_once_with()
                    self.assertIsNone(discovery._sock)
                    self.assertFalse(discovery._running)
                    thread.assert_not_called()

    def test_optional_reuseport_failure_is_reported_and_startup_continues(self):
        discovery = DiscoveryService("local", "Local", 5001)
        with patch("discovery.socket.SO_REUSEPORT", 12345, create=True), patch("discovery.socket.socket") as create_socket, \
                patch("discovery.threading.Thread"):
            sock = create_socket.return_value

            def set_option(level, option, value):
                if option == 12345:
                    raise OSError("Option not supported")

            sock.setsockopt.side_effect = set_option
            with self.assertLogs("discovery", level="WARNING") as logs:
                discovery.start()
            self.assertIn("SO_REUSEPORT", logs.output[0])
            self.assertIn("0.0.0.0:9999", logs.output[0])
            self.assertIn("Option not supported", logs.output[0])
            self.assertTrue(discovery._running)
            sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind.assert_called_once_with(("", 9999))
            sock.settimeout.assert_called_once_with(1.0)
            discovery.stop()
            sock.close.assert_called_once_with()


class BroadcastArgumentTests(unittest.TestCase):
    def test_cli_destination_reaches_discovery(self):
        for destination in (None, "127.255.255.255", "192.168.1.255", "192.168.1.127"):
            with self.subTest(destination=destination):
                argv = ["--name", "Quan", "--port", "5001"]
                if destination:
                    argv.extend(["--bcast", destination])
                with patch("main.FileTransferService"), patch("main.WebAppServer"), patch("main.ChatTransport"), \
                        patch("main.DiscoveryService") as discovery, patch("main.time.sleep", side_effect=KeyboardInterrupt), \
                        contextlib.redirect_stdout(io.StringIO()):
                    main(argv)
                self.assertEqual(discovery.call_args.kwargs["bcast"], destination or "255.255.255.255")
                self.assertEqual(discovery.call_args.kwargs["udp_port"], 9999)

    def test_application_constructor_defaults_remain_compatible(self):
        with patch("main.FileTransferService"), patch("main.WebAppServer"), patch("main.ChatTransport"):
            app = P2PApplication("Local", 5001, 9999, 8001)
        self.assertEqual(app.discovery.bcast, "255.255.255.255")

    def test_invalid_ipv4_arguments_fail_before_startup(self):
        for value in ("bad", "256.1.2.3", "127.1", "::1", "192.168.1.255/24", "", "192.168.1.255 "):
            with self.subTest(value=value):
                stderr = io.StringIO()
                with patch("main.P2PApplication") as application, contextlib.redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as raised:
                        main(["--name", "Quan", "--bcast", value])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--bcast", stderr.getvalue())
                self.assertIn("Invalid IPv4 broadcast address", stderr.getvalue())
                application.assert_not_called()


if __name__ == "__main__":
    unittest.main()
