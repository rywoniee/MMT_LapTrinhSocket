import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch

from discovery import DiscoveryService
from main import P2PApplication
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
            app.transport.connect_to_peer.return_value = True
            self.assertEqual(app.select_peer("minh"), {"ok": True})
            self.assertEqual(app.discovery.get_peer("minh").unread_count, 0)
            self.assertEqual(app.active_peer_id, "minh")
            app.transport.connect_to_peer.assert_called_once()
            app.discovery.mark_peer_connected("minh", True)
            self.assertTrue(app.get_state()["peers"][0]["connected"])


if __name__ == "__main__":
    unittest.main()
