import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.main_window import MainWindow
from src.services.muscl_case_exporter import MusclCaseExporter


PROJECT = Path(__file__).resolve().parents[3] / "examples/quick-start.json"


class QuickStartTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_round_trip_and_export(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        with TemporaryDirectory() as tmp, patch("src.main_window.QMessageBox") as dialogs:
            saved = Path(tmp) / PROJECT.name
            window._load_from_file(str(PROJECT))
            before = window._prepare_muscl_case()
            self.assertIsNotNone(before)
            self.assertTrue(window._save_to_file(str(saved)))
            window._load_from_file(str(saved))
            self.assertFalse(window.command_service.undo_stack)
            self.assertFalse(window.command_service.redo_stack)
            case = window._prepare_muscl_case()
            dialogs.critical.assert_not_called()
            self.assertEqual(case, before)

            output = Path(tmp) / "export"
            output.mkdir()
            MusclCaseExporter.export(case, output)
            names = ("GPUs", "boundary", "external_periodic_force", "medium", "relax",
                     "smooth_perturb", "solid", "start", "subdomain")
            self.assertEqual({p.name for p in output.iterdir()}, {f"__{n}.ini" for n in names})
            start = (output / "__start.ini").read_text().splitlines()
            self.assertEqual([int(row.split()[0]) for row in start[1:3]], [320, 160])
            self.assertEqual([float(row.split()[0]) for row in start[3:5]], [0.03, 0.01])
            boundary = (output / "__boundary.ini").read_text().splitlines()
            self.assertEqual([int(row.split()[0]) for row in boundary[:4]], [0, 2, 0, 1])
