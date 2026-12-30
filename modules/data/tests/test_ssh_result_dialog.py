import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.dialogs.ssh_result_dialog import SSHResultDialog, SSHWorker
from src.services.ssh_client import SSHClientService


class SSHResultDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.dialog = SSHResultDialog(SSHWorker(None, None, case_dir="case"))
        self.addCleanup(self.dialog.deleteLater)
        self.text = self.dialog.output_text.toPlainText

    def test_toggle_during_and_after_run(self):
        dialog = self.dialog
        command = "🚀 Выполняем: " + SSHClientService.MUSCL_BUILD_AND_RUN
        for line in command.splitlines():
            dialog.append_line(line)
        self.assertNotIn("139", self.text())
        dialog.details.click()
        self.assertEqual(self.text(), command)
        dialog.append_line("---Correct to x16 --- > Nx = 320, Ny = 160")
        dialog.append_line("Id_GPU = 0, Name_GPU = NVIDIA")
        dialog.append_line("deviceId = 0")
        dialog.append_line("tmax = 0.030000")
        dialog.append_line("<Time_frame> = 6 ms, frame = 1, iter = 60")
        dialog.append_line("Time = 0.010000")
        dialog.details.click()
        self.assertIn("Кадр 1", self.text())
        dialog.append_line("<Time_frame> = 6 ms, frame = 3, iter = 26")
        dialog.append_line("Time = 0.030000")
        dialog.set_final(True, "")
        summary = self.text()
        self.assertEqual(len(summary.splitlines()), 4)
        for value in ("320 × 160", "NVIDIA", "Кадр 3", "Расчет завершен"):
            self.assertIn(value, summary)
        self.assertNotIn("0.010000", summary)
        dialog.details.click()
        self.assertIn("<Time_frame>", self.text())
        self.assertIn("0.010000", self.text())
        dialog.details.click()
        self.assertEqual(self.text(), summary)

    def test_crash_visible_in_summary(self):
        self.dialog.append_line("MUSCL аварийно завершился (139).")
        self.dialog.set_final(False, "Process exited with status 139")
        self.assertIn("139", self.text())

    def test_failure_before_streaming(self):
        self.dialog.set_final(False, "CLI не найден")
        self.assertIn("CLI не найден", self.text())

    def test_local_read_failure_finishes_worker(self):
        worker = self.dialog.worker
        worker.ssh_client = Mock()
        worker.ssh_client.upload_and_execute.side_effect = PermissionError("compile.ini")
        worker.new_line.connect(self.dialog.append_line)
        worker.finished.connect(self.dialog.set_final)
        worker.run()
        self.assertIn("Расчет не завершен", self.text())
        self.assertIn("compile.ini", self.text())
        self.dialog.details.click()
        self.assertIn("права доступа", self.text())

    def test_results_in_summary(self):
        self.dialog.append_line("Скачивание результатов…")
        self.assertIn("Скачивание", self.text())
        self.dialog.append_line("Результаты сохранены в /tmp/project.results/run")
        self.dialog.set_final(True, "")
        self.assertIn("/tmp/project.results/run", self.text())

    def test_transfer_failure_distinct_from_solver_failure(self):
        self.dialog.append_line("Ошибка скачивания. Результаты на сервере в /run")
        self.dialog.set_final(False, "")
        self.assertIn("Расчет завершен, результаты не скачаны", self.text())
        self.assertIn("/run", self.text())
