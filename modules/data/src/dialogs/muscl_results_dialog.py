from pathlib import Path

import numpy as np
from matplotlib import colormaps
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure
from matplotlib.ticker import AutoLocator, ScalarFormatter
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSlider, QSpinBox, QVBoxLayout,
)

from scipy.ndimage import distance_transform_edt

from src.services.muscl_results import MusclResults
from src.services.wall_pressure import save_pressure_csv, wall_contours
from src.widgets.field_canvas import FieldCanvas
from src.widgets.wall_pressure_plot import draw_pressure


def _time_label(time: float) -> str:
    return f"t = {time:g} расч. ед."


class MusclResultsDialog(QDialog):
    def __init__(self, results: MusclResults, parent=None):
        super().__init__(parent)
        self.results = results
        self._nearest_gas = None
        self._plot_key = None
        self.setWindowTitle(f"Поля MUSCL — {results.directory.name}")
        self.resize(960, 600)
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.quantity = QComboBox()
        self.quantity.addItem("Давление p", "p")
        self.quantity.addItem("Плотность ρ/ρ₀", "r")
        self.quantity.addItem("Давление по контуру p(s)", "wall")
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

        self.contours = None
        self.pressure = None
        wall = QHBoxLayout()
        layout.addLayout(wall)
        self.contour = QComboBox()
        self.contour.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.csv_button = QPushButton("Таблица CSV…")
        self.png_button = QPushButton("График PNG…")
        wall.addWidget(self.contour)
        wall.addStretch()
        wall.addWidget(self.csv_button)
        wall.addWidget(self.png_button)
        self.csv_button.clicked.connect(lambda: self._save_wall("csv"))
        self.png_button.clicked.connect(lambda: self._save_wall("png"))
        self.contour.currentIndexChanged.connect(self.draw_field)

        self.canvas = FieldCanvas(Figure(layout="none"))
        self.canvas.mpl_connect("button_press_event", self._select_face)
        self.canvas.setMinimumSize(600, 320)
        layout.addWidget(self.canvas, 1)
        self.integrals = QLabel()
        self.integrals.setWordWrap(True)
        self.integrals.setToolTip(
            "Среднее по длине выбранного контура. На каждой грани сила давления направлена "
            "против внешней нормали к телу. Вязкие напряжения не учитываются."
        )
        layout.addWidget(self.integrals)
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
        self.canvas.cancel_pending()
        number = self.frame.value()
        self.time.setText(_time_label(self.results.times[number]))
        figure = self.canvas.figure
        wall = self.quantity.currentData() == "wall"
        self.smoothing.setVisible(not wall)
        self.pressure = None
        self.integrals.clear()
        self.integrals.hide()
        for widget in (self.contour, self.csv_button, self.png_button):
            widget.setVisible(wall)
        for button in (self.csv_button, self.png_button):
            button.setEnabled(False)

        try:
            if wall:
                self._draw_wall(number)
                return
            values = self.results.field(number, self.quantity.currentData())
        except (OSError, ValueError) as error:
            figure.clear()
            self._plot_key = None
            self.status.setText(f"{error} Проверьте файлы расчета и откройте папку заново.")
            self.canvas.draw_idle()
            return

        grid = self.results.grid
        low, high = float(values.min()), float(values.max())
        smooth = self.smoothing.isChecked()
        data = self._extend_gas(values) if smooth else values
        key = (self.quantity.currentData(), smooth)
        if self._plot_key != key:
            figure.clear()
            figure.set_layout_engine("none")
            # Подписи шкалы не должны влиять на положение и размер поля.
            axes = figure.add_axes((0.10, 0.16, 0.69, 0.75))
            scale_axes = figure.add_axes((0.82, 0.16, 0.025, 0.75))
            axes.set(xlabel="x, расч. ед.", ylabel="y, расч. ед.")
            self._image = axes.imshow(
                data, origin="lower", extent=grid.extent, aspect="equal",
                interpolation="bilinear" if smooth else "nearest", interpolation_stage="data",
                cmap=colormaps["viridis"].with_extremes(bad="#aaaaaa"),
                vmin=low, vmax=high,
            )
            if smooth and self._nearest_gas is not None:
                axes.imshow(
                    self.results.body, origin="lower", extent=grid.extent, aspect="equal",
                    interpolation="nearest", cmap=ListedColormap(["none", "#aaaaaa"]),
                    vmin=0, vmax=1,
                )
            # Градиент неизменен, при смене кадра обновляем только пределы шкалы.
            self._gradient = scale_axes.imshow(
                np.linspace(0, 1, 256)[:, None], origin="lower", aspect="auto",
                cmap="viridis", interpolation="nearest",
            )
            scale_axes.set_xticks([])
            scale_axes.yaxis.tick_right()
            title = "p, расч. ед." if self.quantity.currentData() == "p" else "ρ/ρ₀ [1]"
            scale_axes.set_title(title, fontsize=10)
            self._plot_key = key
        else:
            self._image.set_data(data)
            self._image.set_clim(low, high)

        scale_axes = self._gradient.axes
        self._gradient.set_visible(low != high)
        if low != high:
            self._gradient.set_extent((0, 1, low, high))
            scale_axes.set_ylim(low, high)
            if not isinstance(scale_axes.yaxis.get_major_locator(), AutoLocator):
                scale_axes.yaxis.set_major_locator(AutoLocator())
                scale_axes.yaxis.set_major_formatter(ScalarFormatter())
            scale = f"Газ от {low:.7g} до {high:.7g}"
        else:
            # Один цвет и одна отметка без искусственного диапазона значений.
            scale_axes.set_facecolor(self._image.to_rgba(low))
            scale_axes.set_ylim(0, 1)
            scale_axes.set_yticks([0.5], [f"{low:.7g}"])
            scale = f"Постоянное значение в газе {low:.7g}"
        self.status.setText(f"{grid.nx} × {grid.ny}    ·    {scale}    ·    Серый цвет — тело")
        self.canvas.show_field(key, number, values.data)

    def _draw_wall(self, frame: int):
        if self.contours is None:
            self.contours = wall_contours(self.results.grid, self.results.body)
            self.contour.blockSignals(True)
            for n, contour in enumerate(self.contours, 1):
                x, y = contour.vertices[0]
                self.contour.addItem(f"Контур {n}   ·   начало ({x:g}, {y:g})")
            self.contour.blockSignals(False)
        if not self.contours:
            self.canvas.figure.clear()
            self._plot_key = None
            self.status.setText(
                "Нет замкнутых контуров. Выберите расчет с телом внутри области "
                "без диагональных касаний."
            )
            self.canvas.draw_idle()
            return
        index = self.contour.currentIndex()
        contour = self.contours[index]
        self.pressure = contour.sample(self.results.field(frame, "p"))
        values = contour.integrate(self.pressure)
        key = ("wall", index)
        figure = self.canvas.figure
        if self._plot_key != key:
            figure.clear()
            figure.set_layout_engine("none")
            figure.subplots_adjust(left=0.11, right=0.97, bottom=0.17, top=0.81, wspace=0.42)
            self.wall_map, self.graph, self._stairs = draw_pressure(
                figure, self.results, contour, self.pressure
            )
            self._plot_key = key
        else:
            for marker in self.markers:
                marker.remove()
            self._stairs.set_data(values=self.pressure)
        low, high = float(self.pressure.min()), float(self.pressure.max())
        margin = 0.05 * (high - low or abs(low) or 1)
        self.graph.set_ylim(low - margin, high + margin)
        grid = self.results.grid
        figure.suptitle(
            f"Давление у стенки   ·   контур {index + 1}   ·   {grid.nx} × {grid.ny}"
            f"   ·   кадр {frame}   ·   {_time_label(self.results.times[frame])}"
        )
        self.markers = []
        self.integrals.setText(
            f"Среднее давление {values.mean_pressure:.8g}    ·    "
            f"Сила давления на единицу глубины    Fx = {values.force_x:.8g}    "
            f"Fy = {values.force_y:.8g}    (расч. ед.)"
        )
        self.integrals.show()
        self.status.setText(
            f"Граней — {len(self.pressure)}, длина — {contour.distance[-1]:.7g} расч. ед. "
            "Оценка по соседней ячейке газа. Нажмите на график или схему для выбора грани."
        )
        self.csv_button.setEnabled(True)
        self.png_button.setEnabled(True)
        self.canvas.draw_idle()

    def _select_face(self, event):
        if self.pressure is None or event.inaxes not in (self.wall_map, self.graph):
            return
        contour = self.contours[self.contour.currentIndex()]
        points = contour.midpoints
        if event.inaxes is self.wall_map:
            k = np.argmin(np.sum((points - (event.xdata, event.ydata)) ** 2, axis=1))
        else:
            k = np.clip(np.searchsorted(contour.distance, event.xdata, side="right") - 1,
                        0, len(points) - 1)
        x, y = points[k]
        s, p = contour.s[k], self.pressure[k]
        for marker in self.markers:
            marker.remove()
        self.markers = [
            axes.plot(a, b, "o", color="#c41b43", markeredgecolor="white", zorder=5)[0]
            for axes, a, b in ((self.wall_map, x, y), (self.graph, s, p))
        ]
        self.status.setText(
            f"Грань {k + 1}   ·   x = {x:.8g}   ·   y = {y:.8g}   ·   "
            f"s = {s:.8g}   ·   p ≈ {p:.8g}   (расч. ед.)"
        )
        self.canvas.draw_idle()

    def _save_wall(self, extension: str):
        index = self.contour.currentIndex()
        frame = self.frame.value()
        name = f"pressure_c{index + 1}_f{frame}.{extension}"
        filename, _ = QFileDialog.getSaveFileName(
            self, "Сохранить распределение давления", str(self.results.directory / name),
            f"{extension.upper()} (*.{extension})"
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != "." + extension:
            path = Path(f"{path}.{extension}")
            if path.exists() and QMessageBox.question(
                self, "Замена файла", f"Заменить {path}?"
            ) != QMessageBox.StandardButton.Yes:
                return
        try:
            if extension == "csv":
                save_pressure_csv(path, self.results.grid, frame, self.results.times[frame],
                                  index + 1, self.contours[index], self.pressure)
            else:
                self.canvas.figure.savefig(path, dpi=200)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Ошибка сохранения", f"{error} Выберите другой файл.")
