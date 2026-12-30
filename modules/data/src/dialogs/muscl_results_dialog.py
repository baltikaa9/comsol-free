from matplotlib import colormaps
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QSlider, QSpinBox, QVBoxLayout,
)

from scipy.ndimage import distance_transform_edt

from src.services.muscl_results import MusclResults


def _time_label(time: float) -> str:
    return f"t = {time:g} расч. ед."


class MusclResultsDialog(QDialog):
    def __init__(self, results: MusclResults, parent=None):
        super().__init__(parent)
        self.results = results
        self._nearest_gas = None
        self.setWindowTitle(f"Поля MUSCL — {results.directory.name}")
        self.resize(960, 600)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.quantity = QComboBox()
        self.quantity.addItem("Давление p", "p")
        self.quantity.addItem("Плотность ρ/ρ₀", "r")
        controls.addWidget(self.quantity)
        self.smoothing = QCheckBox("Сглаживание")
        self.smoothing.setToolTip(
            "Билинейная интерполяция для просмотра. Резкие перепады могут выглядеть плавнее."
        )
        controls.addWidget(self.smoothing)
        controls.addWidget(QLabel("Кадр"))
        self.frame = QSpinBox()
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setTracking(True)
        for widget in (self.frame, slider):
            widget.setRange(0, len(results.times) - 1)
            controls.addWidget(widget)
        slider.valueChanged.connect(self.frame.setValue)
        self.frame.valueChanged.connect(slider.setValue)
        self.time = QLabel()
        metrics = self.time.fontMetrics()
        width = max(metrics.horizontalAdvance(_time_label(t)) for t in results.times)
        self.time.setFixedWidth(width + 4)
        controls.addWidget(self.time)

        self.canvas = FigureCanvasQTAgg(Figure(layout="none"))
        self.canvas.setMinimumSize(600, 320)
        layout.addWidget(self.canvas, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.quantity.currentIndexChanged.connect(self.draw_field)
        self.frame.valueChanged.connect(self.draw_field)
        self.smoothing.toggled.connect(self.draw_field)
        self.draw_field()

    def _extend_gas(self, values):
        # Для интерполяции у стенки подставляем ближайшее значение газа.
        # Индексы зависят только от маски и одинаковы для всех кадров.
        body = self.results.body
        if not body.any():
            return values.data
        if self._nearest_gas is None:
            indices = distance_transform_edt(body, return_distances=False, return_indices=True)
            self._nearest_gas = tuple(axis[body] for axis in indices)
        extended = values.data.copy()
        extended[body] = values.data[self._nearest_gas]
        return extended

    def draw_field(self):
        number = self.frame.value()
        self.time.setText(_time_label(self.results.times[number]))
        figure = self.canvas.figure
        figure.clear()
        try:
            values = self.results.field(number, self.quantity.currentData())
        except (OSError, ValueError) as error:
            self.status.setText(f"{error} Проверьте файлы расчета и откройте папку заново.")
            self.canvas.draw_idle()
            return

        grid = self.results.grid
        # Подписи шкалы не должны влиять на положение и размер поля.
        axes = figure.add_axes((0.10, 0.16, 0.69, 0.75))
        scale_axes = figure.add_axes((0.82, 0.16, 0.025, 0.75))
        axes.set(xlabel="x, расч. ед.", ylabel="y, расч. ед.")
        low, high = float(values.min()), float(values.max())
        smooth = self.smoothing.isChecked() and low != high
        image = axes.imshow(
            self._extend_gas(values) if smooth else values,
            origin="lower", extent=grid.extent, aspect="equal",
            interpolation="bilinear" if smooth else "nearest", interpolation_stage="data",
            cmap=colormaps["viridis"].with_extremes(bad="#aaaaaa"),
            vmin=low, vmax=high,
        )
        if smooth and self._nearest_gas is not None:
            # Маску рисуем без интерполяции поверх сглаженного поля.
            axes.imshow(
                self.results.body, origin="lower", extent=grid.extent, aspect="equal",
                interpolation="nearest", cmap=ListedColormap(["none", "#aaaaaa"]),
                vmin=0, vmax=1,
            )
        if low != high:
            figure.colorbar(image, cax=scale_axes)
            scale = f"Газ от {low:.7g} до {high:.7g}"
        else:
            # Один цвет и одна отметка без искусственного диапазона значений.
            scale_axes.set_facecolor(image.to_rgba(low))
            scale_axes.set_xticks([])
            scale_axes.set_yticks([0.5], [f"{low:.7g}"])
            scale_axes.yaxis.tick_right()
            scale = f"Постоянное значение в газе {low:.7g}"
        title = "p, расч. ед." if self.quantity.currentData() == "p" else "ρ/ρ₀ [1]"
        scale_axes.set_title(title, fontsize=10)
        self.status.setText(f"{grid.nx} × {grid.ny}    ·    {scale}    ·    Серый цвет — тело")
        self.canvas.draw_idle()
