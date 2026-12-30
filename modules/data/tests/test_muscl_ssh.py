import gzip
import os
import struct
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

    def launch(self, status, time="0.03", save=True, save_pressure=True):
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
echo data > 'dat/U(x)_    1.dat'
"""
            if save_pressure:
                script += "echo data > 'grd/p_    1.grd'\n"
        solver.write_text(script + f"exit {status}\n")
        solver.chmod(0o700)
        return subprocess.run(
            ["sh", "-c", SSHClientService._RUN_MUSCL],
            cwd=self.root, capture_output=True, text=True,
        ).returncode

    def test_complete_run(self):
        self.assertEqual(self.launch(1), 0)

    def test_zero_exit_requires_complete_output(self):
        self.assertEqual(self.launch(0, time="0.02"), 1)
        self.assertEqual(self.launch(0, save_pressure=False), 1)
        self.assertEqual(self.launch(0), 0)

    def test_time_precision_matches_solver_journal(self):
        (self.root / "__start.ini").write_text("0\n320\n160\n0.030000012\n")
        self.assertEqual(self.launch(1, time="0.03"), 0)
        self.assertEqual(self.launch(1, time="0.0299999"), 1)
        self.assertEqual(self.launch(1, time="0.03.1"), 1)

    def test_stale_results(self):
        self.assertEqual(self.launch(1), 0)
        self.assertEqual(self.launch(1, save=False), 1)

    def test_incomplete_run(self):
        self.assertEqual(self.launch(1, time="0.02"), 1)

    def test_new_time_with_stale_pressure(self):
        pressure = self.root / "grd/p_    1.grd"
        pressure.write_bytes(b"old")
        os.utime(pressure, (1, 1))
        self.assertEqual(self.launch(1, save_pressure=False), 1)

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

    def test_automatic_download_checks_all_frames_before_publish(self):
        os.utime(self.remote / ".freeflow-results-start", (2, 2))
        start = self.case / "__start.ini"
        start.write_text("0\n3\n2\n0.030000012\n")
        journal = self.remote / "time_frame.dat"
        journal.write_text("0.015 1 2 3\n0.03 1 2 3\n")
        grid = struct.pack("<4shh6d6f", b"DSBB", 3, 2, 0, 2, 0, 1, 0, 1,
                           1, 1, 0, 1, 1, 1)
        mask = self.remote / "ind_cell.grd"
        mask.write_bytes(grid)
        for frame in range(3):
            for name in ("p", "r"):
                (self.remote / "grd" / f"{name}_{frame:5}.grd").write_bytes(grid)

        def run():
            with patch.object(self.client, "_prepare_project_archive",
                              return_value=("case.tar.gz", "case")), patch.object(
                self.client, "_run_cli",
                side_effect=lambda args, out: self.run_local(args, out)
                if "-output" in args else (True, ""),
            ):
                return self.client.upload_and_execute(
                    self.config, case_dir=self.case, results_dir=self.results,
                )

        middle = self.remote / "grd" / "p_    1.grd"
        for file, replacement, expected in (
            (mask, None, "ind_cell.grd"),
            (middle, None, "кадра 1"),
            (middle, grid[:-4] + struct.pack("<f", float("nan")), "NaN"),
            (start, b"0\n4\n2\n0.03\n", "Сетка"),
            (journal, b"0.015 1 2 3\n0.025 1 2 3\n", "конечное время"),
        ):
            with self.subTest(file=file.name, error=expected):
                original = file.read_bytes()
                if replacement is None:
                    file.unlink()
                else:
                    file.write_bytes(replacement)
                ok, log = run()
                file.write_bytes(original)
                self.assertFalse(ok)
                self.assertIn(expected, log)
                self.assertFalse(list(self.results.iterdir()))
        ok, log = run()
        self.assertTrue(ok, log)
        self.assertEqual(len(list(self.results.iterdir())), 1)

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

    def test_interrupted_upload_stops_before_extraction(self):
        with patch.object(self.client, "_prepare_project_archive", return_value=("case.tar.gz", "case")), \
             patch.object(self.client, "_run_cli", side_effect=[(True, ""), (False, "connection lost")]) as cli:
            ok, log = self.client.upload_and_execute(
                self.config, case_dir=self.case, results_dir=self.results,
            )
        self.assertFalse(ok)
        self.assertEqual(cli.call_count, 2)
        self.assertIn("Ошибка загрузки архива", log)
        self.assertIn("connection lost", log)
        self.assertFalse(self.results.exists())

    def test_download_failure_after_calculation(self):
        lines = []
        with patch.object(self.client, "_prepare_project_archive", return_value=("case.tar.gz", "case")), \
             patch.object(self.client, "_run_cli", side_effect=[(True, "")] * 4 + [(False, "connection lost")]):
            ok, log = self.client.upload_and_execute(
                self.config, case_dir=self.case, results_dir=self.results, on_output=lines.append,
            )
        self.assertFalse(ok)
        self.assertEqual(lines[0], "Скачивание результатов…")
        self.assertIn("Ошибка скачивания.", lines[-1])
        self.assertIn(str(self.remote), lines[-1])
        self.assertIn("connection lost", log)
        self.assertFalse(list(self.results.iterdir()))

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

    def test_damaged_gzip_trailer_is_not_published(self):
        journal = self.remote / "time_frame.dat"
        journal.write_text("0.03 1 2 3\n")

        def damaged(args, on_output):
            archive = Path(args[-1])
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(journal, arcname=journal.name)
            data = bytearray(archive.read_bytes())
            data[-8] ^= 1  # Первый байт CRC32 в конце gzip.
            archive.write_bytes(data)
            return True, ""

        with patch.object(self.client, "_run_cli", damaged), self.assertRaises(gzip.BadGzipFile):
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
