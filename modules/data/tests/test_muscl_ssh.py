import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.services.ssh_client import SSHClientService, SSHConfig


@unittest.skipUnless(os.name == "posix", "Команда для Linux")
class MusclSSHTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "__start.ini").write_text("0\n320\n160\n0.03 --- t_max\n")
        for name in ("dat", "grd"):
            (self.root / name).mkdir()

    def launch(self, status, time="0.03", save=True):
        solver = self.root / "shock.out"
        script = """#!/bin/sh
case "$GLIBC_TUNABLES" in
    *glibc.malloc.tcache_count=0) ;;
    *) exit 42 ;;
esac
"""
        if save:
            script += f"""echo '{time} 1 2 3' > time_frame.dat
echo data > 'grd/r_    1.grd'
echo data > 'grd/p_    1.grd'
echo data > 'dat/U(x)_    1.dat'
"""
        solver.write_text(script + f"exit {status}\n")
        solver.chmod(0o700)
        return subprocess.run(
            ["sh", "-c", SSHClientService._RUN_MUSCL],
            cwd=self.root, capture_output=True, text=True,
        ).returncode

    def test_complete_run(self):
        self.assertEqual(self.launch(1), 0)

    def test_stale_results(self):
        self.assertEqual(self.launch(1), 0)
        self.assertEqual(self.launch(1, save=False), 1)

    def test_incomplete_run(self):
        self.assertEqual(self.launch(1, time="0.02"), 1)

    def test_crash_after_save(self):
        self.assertEqual(self.launch(139), 139)


@unittest.skipUnless(os.name == "posix", "Команда для Linux")
class MusclDownloadTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.remote = self.root / "remote run"
        self.remote.mkdir()
        self.results = self.root / "model.results"
        self.config = SSHConfig(remote_dir=str(self.remote), project_path=str(self.remote))
        self.client = SSHClientService(self.root)
        self.client.cli_path.touch()
        self.case = self.root / "case"
        self.case.mkdir()
        (self.case / "__start.ini").write_text("settings")
        for name in ("dat", "grd", "bin"):
            (self.remote / name).mkdir()
        (self.remote / ".freeflow-results-start").touch()

    def run_local(self, args, on_output):
        with open(args[args.index("-output") + 1], "xb") as archive:
            result = subprocess.run(
                ["sh", "-c", args[args.index("-cmd") + 1]],
                stdout=archive, stderr=subprocess.PIPE,
            )
        return result.returncode == 0, result.stderr.decode()

    def test_only_new_results_in_separate_runs(self):
        old = self.remote / "grd/r_   10.grd"
        old.touch()
        os.utime(old, (1, 1))
        os.utime(self.remote / ".freeflow-results-start", (2, 2))
        files = ("time_frame.dat", "ind_cell.grd", "grd/r_    1.grd",
                 "dat/U(x)_    1.dat", "bin/U_    1.bin")
        for name in files:
            (self.remote / name).write_bytes(b"\x00\xff\n")
        with patch.object(self.client, "_run_cli", self.run_local):
            for _ in range(2):
                run = self.client._download_results(self.config, self.results, self.case, None)
                for name in files:
                    self.assertEqual((run / name).read_bytes(), b"\x00\xff\n")
                self.assertFalse((run / "grd" / old.name).exists())
                self.assertEqual((run / "__start.ini").read_text(), "settings")
        self.assertEqual(len(list(self.results.iterdir())), 2)

    def test_stale_time_rejected(self):
        (self.remote / "time_frame.dat").write_text("old")
        os.utime(self.remote / "time_frame.dat", (1, 1))
        with patch.object(self.client, "_run_cli", self.run_local), self.assertRaises(OSError):
            self.client._download_results(self.config, self.results, self.case, None)
        self.assertFalse(list(self.results.iterdir()))

    def test_failed_run_never_downloads(self):
        with patch.object(self.client, "_prepare_project_archive", return_value=("case.tar.gz", "case")), \
             patch.object(self.client, "_run_cli", side_effect=[(True, "")] * 3 + [(False, "139")]), \
             patch.object(self.client, "_download_results") as download:
            ok, _ = self.client.upload_and_execute(
                self.config, case_dir=self.case, results_dir=self.results,
            )
        self.assertFalse(ok)
        download.assert_not_called()

    def test_interrupted_transfer_leaves_no_results(self):
        def interrupt(args, on_output):
            Path(args[-1]).write_bytes(b"partial")
            return False, "connection lost"

        with patch.object(self.client, "_run_cli", interrupt), self.assertRaises(OSError):
            self.client._download_results(self.config, self.results, self.case, None)
        self.assertFalse(list(self.results.iterdir()))

    def test_bad_archive_is_not_published(self):
        def corrupt(args, on_output):
            Path(args[-1]).write_bytes(b"bad gzip")
            return True, ""

        with patch.object(self.client, "_run_cli", corrupt), self.assertRaises(tarfile.ReadError):
            self.client._download_results(self.config, self.results, self.case, None)
        self.assertFalse(list(self.results.iterdir()))

    def test_previous_runs_excluded_from_upload(self):
        saved = self.remote / "model.results" / "run"
        saved.mkdir(parents=True)
        (saved / "time_frame.dat").write_text("previous")
        with tempfile.TemporaryDirectory() as tmp, patch(
            "src.services.ssh_client.tempfile.mkdtemp", return_value=tmp
        ):
            archive, _ = self.client._prepare_project_archive(self.config, case_dir=self.case)
            with tarfile.open(archive) as tar:
                self.assertIn("__start.ini", tar.getnames())
                self.assertNotIn("model.results/run/time_frame.dat", tar.getnames())
