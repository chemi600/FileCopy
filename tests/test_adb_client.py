import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adb_client import AdbClient, AdbError, plan_transfer_groups


ROOT = "/storage/emulated/0"


class TransferPlanningTests(unittest.TestCase):
    def test_sibling_files_share_one_adb_transfer_group(self):
        destination = Path("backup")
        groups = plan_transfer_groups(
            [f"{ROOT}/DCIM/Camera/a.jpg", f"{ROOT}/DCIM/Camera/b.mp4"],
            ROOT,
            destination,
        )

        self.assertEqual(len(groups), 1)
        self.assertEqual(
            groups[0].sources,
            (f"{ROOT}/DCIM/Camera/a.jpg", f"{ROOT}/DCIM/Camera/b.mp4"),
        )
        self.assertEqual(groups[0].local_parent, destination / "DCIM" / "Camera")

    def test_parent_selection_omits_redundant_child(self):
        groups = plan_transfer_groups(
            [f"{ROOT}/DCIM", f"{ROOT}/DCIM/Camera/a.jpg"],
            ROOT,
            Path("backup"),
        )

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].sources, (f"{ROOT}/DCIM",))

    def test_path_outside_shared_storage_is_rejected(self):
        with self.assertRaises(AdbError):
            plan_transfer_groups(["/storage/emulated/0-other/file.jpg"], ROOT, Path("backup"))

    @patch("adb_client.subprocess.Popen")
    def test_sibling_files_are_pulled_with_one_adb_process(self, popen):
        process = popen.return_value
        process.poll.return_value = 0
        process.returncode = 0

        with tempfile.TemporaryDirectory() as temporary_directory:
            client = AdbClient(adb_path="adb")
            client.copy_paths(
                "phone",
                [f"{ROOT}/DCIM/a.jpg", f"{ROOT}/DCIM/b.jpg"],
                Path(temporary_directory),
            )

        self.assertEqual(popen.call_count, 1)
        command = popen.call_args.args[0]
        self.assertIn(f"{ROOT}/DCIM/a.jpg", command)
        self.assertIn(f"{ROOT}/DCIM/b.jpg", command)
        self.assertIn("-a", command)
        self.assertNotIn("-p", command)


if __name__ == "__main__":
    unittest.main()
