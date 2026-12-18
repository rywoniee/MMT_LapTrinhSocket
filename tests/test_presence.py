import errno
import unittest
from unittest.mock import Mock, patch

from core.discovery import DiscoveryService
from main import P2PApplication
from core.protocol import decode_udp_presence, encode_udp_presence


class PresencePacketTests(unittest.TestCase):
    def test_valid_packets(self):
        for status in ("online", "away"):
            for port in (1, 5001, 65535):
                with self.subTest(status=status, port=port):
                    packet = f"HELLO|abc123|Minh|{port}|{status}".encode("utf-8")
                    self.assertEqual(
                        decode_udp_presence(packet),
                        {"peer_id": "abc123", "name": "Minh", "tcp_port": port, "status": status},
                    )

    def test_unicode_name_round_trip(self):
        name = "Minh Nguyễn 🌻"
        packet = encode_udp_presence("abc123", name, 5001, "away")
        self.assertEqual(
            decode_udp_presence(packet),
            {"peer_id": "abc123", "name": name, "tcp_port": 5001, "status": "away"},
        )

    def test_invalid_ports(self):
        for port in ("0", "-1", "65536", "99999", "", "abc", "5001.0", " "):
            with self.subTest(port=port):
                packet = f"HELLO|abc123|Minh|{port}|online".encode("utf-8")
                self.assertIsNone(decode_udp_presence(packet))

    def test_blank_peer_ids_and_names(self):
        for field in (1, 2):
            for value in ("", " ", "\t\r\n", "\u2003"):
                with self.subTest(field=field, value=value):
                    parts = ["HELLO", "abc123", "Minh", "5001", "online"]
                    parts[field] = value
                    self.assertIsNone(decode_udp_presence("|".join(parts).encode("utf-8")))

    def test_invalid_statuses(self):
        for status in ("busy", "", "offline", "Online", "AWAY", " online", "online ", "away\n"):
            with self.subTest(status=status):
                packet = f"HELLO|abc123|Minh|5001|{status}".encode("utf-8")
                self.assertIsNone(decode_udp_presence(packet))

    def test_malformed_packets(self):
        packets = (
            b"BYE|abc123|Minh|5001|online",
            b"hello|abc123|Minh|5001|online",
            b" HELLO|abc123|Minh|5001|online",
            b"HELLO|abc123|Minh|5001",
            b"HELLO|abc123|Minh|5001|online|extra",
            b"HELLO|abc123|Minh|5001|online|",
            b"INVALID_PACKET",
            b"",
            b" \t\n",
            b"\xff",
            b"HELLO|abc123|Minh\xff|5001|online",
        )
        for packet in packets:
            with self.subTest(packet=packet):
                self.assertIsNone(decode_udp_presence(packet))

    def test_listener_continues_after_rejected_packets(self):
        callback = Mock()
        discovery = DiscoveryService("local", "Local", 5001, event_callback=callback)
        discovery._stop_event.clear()
        discovery._sock = Mock()
        discovery._sock.recvfrom.side_effect = [
            (b"\xff", ("127.0.0.2", 9999)),
            (b"HELLO||Minh|5001|online", ("127.0.0.2", 9999)),
            (b"HELLO|abc123|Minh|99999|online", ("127.0.0.2", 9999)),
            (b"HELLO|abc123|Minh|5001|busy", ("127.0.0.2", 9999)),
            (b"HELLO|abc123|Minh|5001|away", ("127.0.0.2", 9999)),
            (b"HELLO|abc123|Changed|5001|busy", ("127.0.0.3", 9999)),
            OSError("Socket closed"),
        ]

        with self.assertLogs("core.discovery", level="ERROR"):
            discovery._listen_loop()

        self.assertEqual(len(discovery.get_peers()), 1)
        peer = discovery.get_peer("abc123")
        self.assertEqual(
            (peer.name, peer.ip, peer.tcp_port, peer.status),
            ("Minh", "127.0.0.2", 5001, "away"),
        )
        callback.assert_called_once()
        self.assertEqual(callback.call_args.args[0].type, "PEER_ONLINE")
        self.assertEqual(discovery._sock.recvfrom.call_count, 7)

    def test_oversized_datagram_error_does_not_stop_listener(self):
        callback = Mock()
        discovery = DiscoveryService("local", "Local", 5001, event_callback=callback)
        discovery._stop_event.clear()
        sock = Mock()
        discovery._sock = sock

        def receive(_):
            if sock.recvfrom.call_count == 1:
                raise OSError(errno.EMSGSIZE, "Datagram too large")
            if sock.recvfrom.call_count == 2:
                return encode_udp_presence("valid", "Valid", 5002, "online"), ("127.0.0.1", 9999)
            discovery.stop()
            raise OSError("Closed")

        sock.recvfrom.side_effect = receive
        discovery._listen_loop()
        callback.assert_called_once()
        self.assertEqual(discovery.get_peers()[0].peer_id, "valid")


class LocalStatusTests(unittest.TestCase):
    def setUp(self):
        with patch("main.FileTransferService"), patch("main.WebAppServer"):
            self.app = P2PApplication("Minh", 5001, 9999, 8001)
        self.app.discovery.broadcast_now = Mock()

    def test_invalid_status_preserves_state_without_broadcast(self):
        invalid_statuses = ("busy", "", "offline", "ONLINE", " online", "away ", None, 1, [], {})
        for previous in ("online", "away"):
            for status in invalid_statuses:
                with self.subTest(previous=previous, status=status):
                    self.app.discovery.status = previous

                    result = self.app.set_status(status)

                    self.assertFalse(result["ok"])
                    self.assertIn("online", result["error"])
                    self.assertIn("away", result["error"])
                    self.assertEqual(self.app.discovery.status, previous)
                    self.app.discovery.broadcast_now.assert_not_called()
                    self.app.web_app.push_event.assert_not_called()

    def test_valid_status_updates_and_broadcasts(self):
        for status in ("away", "online"):
            with self.subTest(status=status):
                self.app.discovery.broadcast_now.reset_mock()
                self.app.web_app.push_event.reset_mock()

                self.assertEqual(self.app.set_status(status), {"ok": True})

                self.assertEqual(self.app.discovery.status, status)
                self.app.discovery.broadcast_now.assert_called_once_with()
                self.app.web_app.push_event.assert_called_once()
                event = self.app.web_app.push_event.call_args.args[0]
                self.assertEqual(event.type, "STATUS_CHANGED")
                self.assertEqual(event.payload, {"status": status})


if __name__ == "__main__":
    unittest.main()
