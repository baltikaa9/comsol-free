import re

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QCheckBox,
    QPlainTextEdit,
    QVBoxLayout,
)


class SSHWorker(QThread):
    new_line = Signal(str)
    finished = Signal(bool, str)

    def __init__(
        self, ssh_client, config, mesh_file: str | None = None, case_dir=None, results_dir=None
    ):
        super().__init__()
        self.ssh_client = ssh_client
        self.config = config
        self.mesh_file = mesh_file
        self.case_dir = case_dir
        self.results_dir = results_dir

    def run(self):
        def on_output(line: str):
            self.new_line.emit(line)

        try:
            success, output = self.ssh_client.upload_and_execute(
                self.config,
                mesh_file=self.mesh_file,
                on_output=on_output,
                case_dir=self.case_dir,
                results_dir=self.results_dir,
            )
        except (OSError, ValueError) as error:
            success = False
            output = f"❌ Проверьте файлы проекта и права доступа. {error}"
            on_output(output)
        self.finished.emit(success, output)

    def stop(self):
        """Останавливает выполнение воркера и дочернего процесса."""
        if self.isRunning():
            self.ssh_client.stop_cli()
            self.quit()
            self.wait()


class SSHResultDialog(QDialog):
    def __init__(self, worker: SSHWorker, parent=None):
        super().__init__(parent)
        self.worker = worker
        self._muscl = bool(worker.case_dir)
        self._log: list[str] = []
        self._summary = {"status": "Подготовка расчета…"}
        self._devices: dict[str, str] = {}
        self._target = ""
        self._frame = ""
        self.setWindowTitle("Расчет MUSCL по SSH" if self._muscl else "Результат операции SSH")
        self.setModal(False)
        self.resize(600, 400)

        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        # Текстовое поле для вывода
        self.output_text = QPlainTextEdit()
        self.output_text.setFont(QFont("Consolas", 10))
        self.output_text.setReadOnly(True)
        layout.addWidget(self.output_text)

        self.details = QCheckBox("Полный журнал", self)
        if self._muscl:
            layout.addWidget(self.details)
            self.details.toggled.connect(self._refresh)
            self._refresh()
        else:
            self.details.hide()

        # Кнопки
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reject(self):
        """Переопределяем, чтобы остановить воркер при закрытии."""
        if self.worker and self.worker.isRunning():
            self.worker.stop()
        super().reject()

    def _refresh(self):
        lines = self._log if self.details.isChecked() else self._summary.values()
        self.output_text.setPlainText("\n".join(lines))
        scrollbar = self.output_text.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def append_line(self, line: str):
        if not self._muscl:
            self.output_text.appendPlainText(line)
            return

        self._log.append(line)
        if self.details.isChecked():
            self.output_text.appendPlainText(line)

        if line == "Скачивание результатов…":
            self._summary["status"] = line
        elif line.startswith(("Результаты сохранены в ", "Ошибка скачивания.")):
            self._summary["results"] = line
        elif line.startswith("Компилятор:"):
            self._summary["status"] = "Компиляция MUSCL…"
        elif line.startswith("tmax = "):
            self._target = line.split(" = ", 1)[1]
        elif match := re.search(r"^---Correct .*Nx = (\d+), Ny = (\d+)", line):
            self._summary["grid"] = f"Сетка  {match[1]} × {match[2]}"
        elif line == "Start GPU":
            self._summary["status"] = "Инициализация GPU…"
        elif match := re.match(r"Id_GPU = (\d+), Name_GPU = (.+)", line):
            self._devices[match[1]] = match[2]
        elif line.startswith("deviceId = "):
            device = line.split(" = ", 1)[1]
            self._summary["gpu"] = f"GPU  {self._devices.get(device, device)}"
            self._summary["status"] = "Идет расчет…"
        elif line.startswith("<Time_frame>") and (match := re.search(r"frame = (\d+)", line)):
            self._frame = match[1]
        elif line.startswith("Time = "):
            current = line.split(" = ", 1)[1]
            target = f" из {self._target}" if self._target else ""
            frame = f"Кадр {self._frame}   " if self._frame else ""
            self._summary["progress"] = f"{frame}Время {current}{target}"
        elif line.startswith(("❌", "MUSCL аварийно", "nvcc не найден")) or "error:" in line.lower():
            self._summary.setdefault("error", line)
        else:
            return

        if not self.details.isChecked():
            self._refresh()

    def set_final(self, success: bool, output: str):
        if not self._muscl:
            self.output_text.appendPlainText("✅ Успешно" if success else "❌ Ошибка")
            return

        download_failed = self._summary.get("results", "").startswith("Ошибка скачивания.")
        if not success and not download_failed and "error" not in self._summary:
            reason = output.strip().rpartition("\n")[2] or "Откройте полный журнал."
            self._summary["error"] = reason
            if reason not in self._log:
                self._log.append(reason)
        status = "✅ Расчет завершен" if success else "❌ Расчет не завершен"
        if download_failed:
            status = "⚠ Расчет завершен, результаты не скачаны"
        self._summary["status"] = status
        self._log.append(status)
        self._refresh()
