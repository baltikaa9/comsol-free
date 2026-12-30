"""Два расчета quick-start через SSH на этой машине. Запуск из modules/data."""
import getpass
import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "modules/data"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.dialogs.ssh_result_dialog import SSHResultDialog
from src.main_window import MainWindow
from src.services.muscl_results import MusclResults
from src.services.ssh_client import SSHConfig


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.relative_to(folder): digest(p) for p in folder.rglob("*") if p.is_file()}


class LoopbackTest(unittest.TestCase):
    def test_two_runs(self):
        app = QApplication.instance() or QApplication([])
        window = MainWindow()
        source = ROOT / "muscl_test/MUSCL-2D-CUDA_v4_1.cu"
        project = ROOT / "examples/quick-start.json"
        for path in (source, project, window.ssh_client.cli_path):
            print(path.name, digest(path))
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp, patch.object(tempfile, "tempdir", tmp):
            root = Path(tmp)
            cuda = root / "cuda"
            cuda.mkdir()
            shutil.copy2(source, cuda)
            old = Path("grd/r_   10.grd")
            (cuda / "grd").mkdir()
            (cuda / old).write_bytes(b"old frame")
            os.utime(cuda / old, (1, 1))
            saved = root / project.name
            with patch("src.main_window.QMessageBox") as dialogs:
                window._load_from_file(str(project))
                self.assertTrue(window._save_to_file(str(saved)))
                window._load_from_file(str(saved))
                dialogs.critical.assert_not_called()
            results = cuda / "quick-start.results"
            previous = {}
            print("run\tfile\tserver_sha256\tlocal_sha256")
            for number in (1, 2):
                remote = root / f"remote-{number}"
                config = SSHConfig(user=getpass.getuser(), host="localhost",
                                   project_path=str(cuda), remote_dir=str(remote))
                with patch.object(window, "_choose_ssh_config", return_value=config), \
                     patch.object(window, "_start_ssh_worker") as start:
                    window.run_muscl_ssh()
                worker, = start.call_args.args
                dialog = SSHResultDialog(worker)
                worker.new_line.connect(dialog.append_line)
                worker.finished.connect(dialog.set_final)
                status = []
                worker.finished.connect(lambda ok, output: status.append(ok))
                worker.run()
                summary = dialog.output_text.toPlainText()
                self.assertEqual(status, [True], summary)
                self.assertIn("Кадр 3", summary)
                self.assertIn("Результаты сохранены в ", summary)
                dialog.details.click()
                log = dialog.output_text.toPlainText()
                for time in ("0.010000", "0.020000", "0.030000"):
                    self.assertIn(f"Time = {time}", log)
                confirmation = "MUSCL вернул код 1. Конечное время достигнуто, файлы последнего кадра обновлены."
                self.assertIn(confirmation, log)
                self.assertEqual(source.read_bytes(), (remote / source.name).read_bytes())
                self.assertFalse((remote / results.name).exists())
                self.assertEqual((remote / old).read_bytes(), b"old frame")
                for folder, hashes in previous.items():
                    self.assertEqual(snapshot(folder), hashes)
                run, = set(results.iterdir()) - previous.keys()
                previous[run] = snapshot(run)
                print(number, run.name, confirmation)
                print(summary.replace(str(results), results.name))
                print((run / "time_frame.dat").read_text().strip())
                inputs = {p.name for p in Path(worker.case_dir).glob("__*.ini")}
                self.assertEqual(len(inputs), 9)
                expected = {Path(p) for p in inputs | {"time_frame.dat", "ind_cell.grd"}}
                for frame in range(4):
                    expected.update(Path(f"grd/{field}_{frame:5d}.grd")
                                    for field in ("T", "Tv", "VV", "p", "r", "u", "v"))
                    expected.update(Path(f"dat/U({axis})_{frame:5d}.dat") for axis in "xy")
                self.assertEqual(set(previous[run]), expected)
                marker = (remote / ".freeflow-results-start").stat().st_mtime_ns
                for name in sorted(expected):
                    server = remote / name
                    if name.name in inputs:
                        self.assertEqual(server.read_bytes(), (Path(worker.case_dir) / name).read_bytes())
                    else:
                        self.assertGreater(server.stat().st_mtime_ns, marker)
                    self.assertEqual(server.read_bytes(), (run / name).read_bytes(), str(name))
                    print(number, name, digest(server), previous[run][name], sep="\t")
                data = MusclResults(run)
                self.assertEqual(data.times, [0, 0.01, 0.02, 0.03])
                for index in range(4):
                    for field in ("p", "r"):
                        self.assertEqual(data.field(index, field).shape, (160, 320))
                print(number, "times", data.times, "nx", data.grid.nx, "ny", data.grid.ny)
                dialog.deleteLater()
            print("PASS: 2 runs, 9 inputs and 38 outputs per run, first run unchanged")


if __name__ == "__main__":
    unittest.main()
