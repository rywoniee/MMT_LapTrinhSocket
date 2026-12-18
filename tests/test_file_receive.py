import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.file_transfer import FileTransferService


class ReceiveFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.existing = self.root / "course slides.txt"
        self.existing.write_bytes(b"keep original")
        self.neighbor = self.root / "neighbor.txt"
        self.neighbor.write_bytes(b"keep neighbor")
        self.events = []
        self.service = FileTransferService(Mock(), str(self.root), self.events.append)
        self.addCleanup(self.service.stop)
        self.meta = {"transfer_id": "test", "filename": self.existing.name, "file_size": 3}

    def packet(self, kind, data=b""):
        self.service.handle_file_packet("sender", kind, self.meta, data)

    def assert_preserved(self):
        self.assertEqual(self.existing.read_bytes(), b"keep original")
        self.assertEqual(self.neighbor.read_bytes(), b"keep neighbor")

    def test_repeated_receives_choose_numbered_names_without_overwriting(self):
        for number in (1, 2):
            self.packet("FILE_START")
            self.packet("FILE_CHUNK", b"new")
            self.packet("FILE_END")
            self.assertEqual((self.root / f"course slides ({number}).txt").read_bytes(), b"new")
        self.assert_preserved()
        self.assertFalse(list(self.root.glob("*.part")))

    def test_cancel_and_disconnect_remove_only_incomplete_download(self):
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                self.packet("FILE_START")
                self.packet("FILE_CHUNK", b"a")
                if cancel:
                    self.packet("FILE_CANCEL")
                else:
                    self.service.cleanup_peer_transfers("sender")
                self.assertEqual(self.service._incoming, {})
                self.assertFalse(list(self.root.glob("*.part")))
                self.assertEqual(self.events[-1].type, "FILE_ERROR")
                self.assert_preserved()

    def check_receive_error(self, operation):
        error = PermissionError("Disposable receive failure")
        if operation == "open":
            with patch("core.file_transfer.open", side_effect=error):
                self.packet("FILE_START")
        else:
            self.packet("FILE_START")
            if operation == "write":
                session = self.service._incoming["test"]
                with patch.object(session["fh"], "write", side_effect=error):
                    self.packet("FILE_CHUNK", b"new")
            else:
                self.packet("FILE_CHUNK", b"new")
                with patch("core.file_transfer.os.replace", side_effect=error):
                    self.packet("FILE_END")
        errors = [event for event in self.events if event.type == "FILE_ERROR"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].payload["peer_id"], "sender")
        self.assertIn(str(error), errors[0].payload["message"])
        self.assertEqual(self.service._incoming, {})
        self.assertFalse(list(self.root.glob("*.part")))
        self.assert_preserved()
        self.packet("FILE_START")
        self.packet("FILE_CHUNK", b"new")
        self.packet("FILE_END")
        self.assertEqual(self.events[-1].payload["status"], "completed")

    def test_open_error_reports_and_allows_subsequent_transfer(self):
        self.check_receive_error("open")

    def test_write_error_reports_and_allows_subsequent_transfer(self):
        self.check_receive_error("write")

    def test_rename_error_reports_and_allows_subsequent_transfer(self):
        self.check_receive_error("replace")


if __name__ == "__main__":
    unittest.main()
