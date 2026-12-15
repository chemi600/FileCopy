import tempfile
import threading
import unittest
from pathlib import Path

from adb_client import TransferCancelled
from mtp_client import MtpClient, MtpError


class FakeMtpError(Exception):
    pass


class FakeMtpCancelledError(FakeMtpError):
    pass


class FakeItem:
    def __init__(self, name, is_dir, mtime=0):
        self.name = name
        self.is_dir = is_dir
        self.mtime = mtime


class FakeSession:
    def __init__(self):
        self.downloads = []
        self.cancel_download = False
        self.directories = {
            "": [FakeItem("Internal shared storage", True)],
            "Internal shared storage": [FakeItem("DCIM", True)],
            "Internal shared storage/DCIM": [
                FakeItem("Camera", True),
                FakeItem("sample.jpg", False, 1_700_000_000),
            ],
            "Internal shared storage/DCIM/Camera": [
                FakeItem("photo.jpg", False, 1_700_000_100)
            ],
        }

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def listdir(self, path=""):
        return self.directories.get(path, [])

    def download(self, remote_path, local_path, overwrite=True, cancel_check=None):
        if self.cancel_download or (cancel_check and cancel_check()):
            raise FakeMtpCancelledError("cancelled")
        local_path = Path(local_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(remote_path.encode("utf-8"))
        self.downloads.append(remote_path)


class FakeDevice:
    device_id = "mtp-device-id"
    name = "Test Android"

    def __init__(self):
        self.session_instance = FakeSession()
        self.session_calls = 0

    def session(self, read_only=False):
        self.session_calls += 1
        return self.session_instance

    def is_locked(self):
        return not self.session_instance.directories.get("")


class FakeLibrary:
    MTPCancelledError = FakeMtpCancelledError
    MTPDeviceNotFoundError = FakeMtpError
    MTPDeviceLockedError = FakeMtpError
    MTPTimeoutError = FakeMtpError
    WPDNotAvailableError = FakeMtpError
    MTPError = FakeMtpError

    def __init__(self):
        self.device = FakeDevice()

    def is_available(self):
        return True

    def list_devices(self):
        return [self.device]

    def connect(self, _serial):
        return self.device


class MtpClientTests(unittest.TestCase):
    def setUp(self):
        self.library = FakeLibrary()
        self.client = MtpClient(self.library)

    def test_device_discovery_and_directory_listing(self):
        devices = self.client.list_devices()
        entries = self.client.list_directory(
            self.library.device.device_id, "Internal shared storage/DCIM"
        )

        self.assertEqual(devices[0].display_name, "Test Android")
        self.assertEqual([entry.name for entry in entries], ["Camera", "sample.jpg"])
        self.assertEqual(entries[1].modified_at, 1_700_000_000)

    def test_empty_locked_device_root_has_actionable_error(self):
        self.library.device.session_instance.directories[""] = []

        with self.assertRaisesRegex(MtpError, "Unlock it"):
            self.client.list_directory(self.library.device.device_id, "")

    def test_directory_copy_reuses_one_mtp_session_and_preserves_tree(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            failures = self.client.copy_paths(
                self.library.device.device_id,
                [("Internal shared storage/DCIM", True, None)],
                Path(temporary_directory),
            )
            target = Path(temporary_directory) / "Internal shared storage" / "DCIM"

            self.assertEqual(failures, [])
            self.assertEqual(self.library.device.session_calls, 1)
            self.assertEqual(
                (target / "Camera" / "photo.jpg").read_bytes(),
                b"Internal shared storage/DCIM/Camera/photo.jpg",
            )
            self.assertEqual(
                (target / "sample.jpg").read_bytes(),
                b"Internal shared storage/DCIM/sample.jpg",
            )
            self.assertAlmostEqual(
                (target / "sample.jpg").stat().st_mtime,
                1_700_000_000,
                places=0,
            )

    def test_directory_selection_removes_redundant_child_and_reports_progress(self):
        progress = []
        with tempfile.TemporaryDirectory() as temporary_directory:
            self.client.copy_paths(
                self.library.device.device_id,
                [
                    ("Internal shared storage/DCIM", True, None),
                    ("Internal shared storage/DCIM/sample.jpg", False, None),
                ],
                Path(temporary_directory),
                on_progress=lambda *event: progress.append(event),
            )

        self.assertEqual(len(self.library.device.session_instance.downloads), 2)
        self.assertEqual(len(progress), 2)

    def test_invalid_parent_traversal_is_rejected(self):
        with self.assertRaises(MtpError):
            self.client._normalize_selections([("../outside.txt", False, None)])

    def test_cancellation_stops_before_transferring(self):
        cancellation = threading.Event()
        cancellation.set()
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaises(TransferCancelled):
                self.client.copy_paths(
                    self.library.device.device_id,
                    [("Internal shared storage/DCIM", True, None)],
                    Path(temporary_directory),
                    cancel_event=cancellation,
                )
        self.assertEqual(self.library.device.session_instance.downloads, [])

    def test_library_cancellation_is_reported_as_transfer_cancellation(self):
        self.library.device.session_instance.cancel_download = True
        with tempfile.TemporaryDirectory() as temporary_directory:
            with self.assertRaises(TransferCancelled):
                self.client.copy_paths(
                    self.library.device.device_id,
                    [("Internal shared storage/DCIM/sample.jpg", False, None)],
                    Path(temporary_directory),
                )


if __name__ == "__main__":
    unittest.main()
