"""Приемочные проверки окна результатов, см. docs/nir10/README.md."""

import csv
import os
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from matplotlib import colormaps
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QSlider

from src.dialogs.muscl_results_dialog import MusclResultsDialog
from src.main_window import MainWindow
from src.services.muscl_results import MusclResults


ROOT = Path(__file__).resolve().parents[3]
J, I = np.indices((6, 8))
BODY = np.zeros((6, 8), dtype=bool)
BODY[1, 1] = True
BODY[3:5, 5:7] = True
P = 1 + I + 10 * J
PRESSURE = (P, 200 - 2 * P, np.full(P.shape, 7.25))
DENSITY = [(8 - I + 10 * J) / 8 + n / 4 for n in range(3)]


def write_grid(path, data):
    header = struct.pack("<4shh6d", b"DSBB", 8, 6, -3, 11, -0.5, 4.5,
                         data.min(), data.max())
    path.write_bytes(header + data.astype("<f4").tobytes())


def point(canvas, axes, x, y):
    """Из расчетных координат в логические пиксели Qt с началом сверху."""
    u, v = axes.transData.transform((x, y)) / canvas.devicePixelRatioF()
    return QPoint(round(u), round(canvas.height() - v))


class ResultsInterfaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = self.root / "control"
        (self.run / "grd").mkdir(parents=True)
        write_grid(self.run / "ind_cell.grd", ~BODY)
        (self.run / "time_frame.dat").write_text("0.02\n0.075\n")
        for key, fields in (("p", PRESSURE), ("r", DENSITY)):
            for n, data in enumerate(fields):
                write_grid(self.run / "grd" / f"{key}_{n}.grd", np.where(BODY, 999, data))

    def open_control(self):
        dialog = MusclResultsDialog(MusclResults(self.run))
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def snapshot(self, dialog, name):
        folder = os.environ.get("NIR10_SHOTS")
        if folder:
            self.app.processEvents()
            path = Path(folder) / f"{name}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.assertTrue(dialog.grab().save(str(path)))

    def check_colors(self, dialog, data, title):
        self.app.processEvents()
        canvas = dialog.canvas
        field, scale = canvas.figure.axes
        self.assertEqual(field.get_xlabel(), "x, расч. ед.")
        self.assertEqual(field.get_ylabel(), "y, расч. ед.")
        self.assertEqual(field.get_xlim(), (-4, 12))
        self.assertEqual(field.get_ylim(), (-1, 5))
        self.assertAlmostEqual(field.bbox.width / field.bbox.height, 16 / 6)
        self.assertEqual(scale.get_title(), title)
        low, high = data[~BODY].min(), data[~BODY].max()
        self.assertEqual(field.images[0].get_clim(), (low, high))
        pixels = canvas.grab().toImage()

        def rgb(axes, x, y):
            pos = point(canvas, axes, x, y) * pixels.devicePixelRatio()
            return pixels.pixelColor(pos).getRgb()[:3]

        # Эталон не использует нормировку, палитру или массив из проверяемого окна.
        viridis = colormaps["viridis"]
        for j, i in np.ndindex(data.shape):
            fraction = (data[j, i] - low) / (high - low) if high > low else 0.0
            expected = (170, 170, 170) if BODY[j, i] else viridis(fraction, bytes=True)[:3]
            actual = rgb(field, -3 + 2 * i, -0.5 + j)
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1, err_msg=f"{i=}, {j=}")
        if high == low:
            self.assertEqual([t.get_text() for t in scale.get_yticklabels()], ["7.25"])
            self.assertEqual(rgb(scale, 0.5, 0.5), viridis(0.0, bytes=True)[:3])
        else:
            self.assertEqual(scale.get_ylim(), (low, high))
            for fraction in (0.25, 0.5, 0.75):
                actual = rgb(scale, 0.5, low + fraction * (high - low))
                np.testing.assert_allclose(actual, viridis(fraction, bytes=True)[:3],
                                           rtol=0, atol=3)

    def test_field_pixels_and_controls(self):
        dialog = self.open_control()
        slider = dialog.findChild(QSlider)
        self.assertEqual((slider.minimum(), slider.maximum()), (0, 2))
        self.assertFalse(dialog.smoothing.isChecked())
        self.check_colors(dialog, P, "p, расч. ед.")
        self.snapshot(dialog, "pressure")
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.assertEqual(dialog.frame.value(), 1)
        self.assertEqual(dialog.time.text(), "t = 0.02 расч. ед.")
        self.check_colors(dialog, PRESSURE[1], "p, расч. ед.")
        QTest.keyClick(dialog.quantity, Qt.Key.Key_Down)
        self.check_colors(dialog, DENSITY[1], "ρ/ρ₀ [1]")
        self.snapshot(dialog, "density")
        dialog.smoothing.click()
        self.app.processEvents()
        field, scale = dialog.canvas.figure.axes
        self.assertEqual(scale.get_ylim(), (0.375, 7.5))
        self.assertEqual(field.images[0].get_interpolation(), "bilinear")
        np.testing.assert_array_equal(field.images[1].get_array(), BODY)
        self.snapshot(dialog, "smooth")
        dialog.smoothing.click()
        dialog.quantity.setCurrentIndex(0)
        dialog.frame.stepUp()
        dialog.frame.stepUp()
        self.assertEqual(slider.value(), 2)
        self.assertEqual(dialog.time.text(), "t = 0.075 расч. ед.")
        self.check_colors(dialog, PRESSURE[2], "p, расч. ед.")
        self.snapshot(dialog, "constant")
        dialog.frame.setValue(0)
        self.check_colors(dialog, P, "p, расч. ед.")

    def test_two_bodies_and_mouse(self):
        dialog = self.open_control()
        dialog.quantity.setCurrentIndex(2)
        self.assertEqual(dialog.contour.count(), 2)
        self.assertTrue(dialog.smoothing.isHidden())
        self.assertEqual(dialog.graph.get_xlabel(), "s, расч. ед.")
        self.assertEqual(dialog.graph.get_ylabel(), "p, расч. ед.")

        def check_graph(edges, values, mean, fx, fy):
            self.app.processEvents()
            stairs = dialog._stairs.get_data()
            np.testing.assert_array_equal(stairs.edges, edges)
            np.testing.assert_array_equal(stairs.values, values)
            self.assertEqual(dialog.graph.get_xlim(), (0, edges[-1]))
            self.assertIn(f"Среднее давление {mean} ", dialog.integrals.text())
            self.assertIn(f"Fx = {fx} ", dialog.integrals.text())
            self.assertIn(f"Fy = {fy} ", dialog.integrals.text())

        check_graph([0, 2, 3, 5, 6], [2, 13, 22, 11], 12, -2, -40)
        QTest.keyClick(dialog.contour, Qt.Key.Key_Down)
        edges = [0, 2, 4, 5, 6, 8, 10, 11, 12]
        values = np.array([26, 27, 38, 48, 57, 56, 45, 35])
        check_graph(edges, values, 41.5, -6, -120)
        dialog.frame.setValue(1)
        self.assertEqual(dialog.contour.currentIndex(), 1)
        check_graph(edges, 200 - 2 * values, 117, 12, 240)

        def click(axes, x, y):
            pos = point(dialog.canvas, axes, x, y)
            QTest.mouseClick(dialog.canvas, Qt.MouseButton.LeftButton, pos=pos)
            self.app.processEvents()

        click(dialog.graph, 4.5, 124)
        self.assertIn("Грань 3 ", dialog.status.text())
        np.testing.assert_array_equal(dialog.markers[0].get_xydata(), [[10, 2.5]])
        click(dialog.wall_map, 7, 4)
        self.assertIn("Грань 6 ", dialog.status.text())
        self.assertIn("p ≈ 88 ", dialog.status.text())
        np.testing.assert_array_equal(dialog.markers[1].get_xydata(), [[9, 88]])
        self.snapshot(dialog, "wall")
        dialog.frame.setValue(2)
        self.assertFalse(dialog.markers)
        check_graph(edges, [7.25] * 8, 7.25, 0, 0)

    def test_bad_frame_and_recovery(self):
        dialog = self.open_control()
        dialog.frame.setValue(1)
        self.app.processEvents()
        dialog.quantity.setCurrentIndex(2)
        dialog.frame.setValue(0)
        self.app.processEvents()
        path = self.run / "grd/p_1.grd"
        path.write_bytes(path.read_bytes()[:-4] + struct.pack("<f", np.nan))
        dialog.frame.setValue(1)
        self.app.processEvents()
        self.assertFalse(dialog.canvas.figure.axes)
        self.assertIsNone(dialog.pressure)
        self.assertFalse(dialog.integrals.text())
        self.assertFalse(dialog.csv_button.isEnabled())
        self.assertFalse(dialog.png_button.isEnabled())
        self.assertIn("p_1.grd", dialog.status.text())
        self.assertIn("NaN", dialog.status.text())
        self.assertEqual(np.ptp(np.asarray(dialog.canvas.buffer_rgba())[:, :, :3]), 0)
        self.snapshot(dialog, "damaged")
        dialog.quantity.setCurrentIndex(0)
        self.app.processEvents()
        self.assertFalse(dialog.canvas.figure.axes)
        self.assertIn("NaN", dialog.status.text())
        self.assertEqual(np.ptp(np.asarray(dialog.canvas.buffer_rgba())[:, :, :3]), 0)
        dialog.quantity.setCurrentIndex(1)
        self.check_colors(dialog, DENSITY[1], "ρ/ρ₀ [1]")
        dialog.frame.setValue(0)
        dialog.quantity.setCurrentIndex(0)
        self.check_colors(dialog, P, "p, расч. ед.")

    def test_export_cancel_error_and_retry(self):
        dialog = self.open_control()
        dialog.quantity.setCurrentIndex(2)
        dialog.contour.setCurrentIndex(1)
        export = self.root / "profile.csv"
        invalid = self.root / "missing" / export.name
        with (
            patch.object(QFileDialog, "getSaveFileName",
                         side_effect=[("", ""), (str(invalid), ""), (str(export), "")]),
            patch.object(QMessageBox, "warning") as warn,
        ):
            dialog.csv_button.click()
            warn.assert_not_called()
            self.assertFalse(export.exists())
            dialog.csv_button.click()
            warn.assert_called_once()
            self.assertIn("Выберите другой файл", warn.call_args.args[2])
            self.assertFalse(invalid.exists())
            dialog.csv_button.click()
            warn.assert_called_once()
        with export.open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual({row["contour"] for row in rows}, {"2"})
        self.assertEqual([float(row["p"]) for row in rows], [26, 27, 38, 48, 57, 56, 45, 35])

    def test_cancel_wrong_directory_and_damaged_header(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        (self.run / "grd/p_1.grd").write_bytes(b"DSBB")
        with (
            patch.object(QFileDialog, "getExistingDirectory",
                         side_effect=["", str(self.run / "grd"), str(self.run)]),
            patch.object(MusclResultsDialog, "exec") as show,
            patch.object(QMessageBox, "warning") as warn,
        ):
            window.actionMusclResults.trigger()
            warn.assert_not_called()
            window.actionMusclResults.trigger()
            self.assertIn("ind_cell.grd", warn.call_args.args[2])
            window.actionMusclResults.trigger()
            self.assertEqual(warn.call_count, 2)
            self.assertIn("p_1.grd — неполный заголовок", warn.call_args.args[2])
            show.assert_not_called()

    def check_run(self, dialog, name, body_count):
        self.assertEqual(dialog.results.directory, self.root / name)
        self.assertEqual(dialog.windowTitle(), f"Поля MUSCL — {name}")
        self.assertEqual(dialog.quantity.currentData(), "p")
        self.assertEqual(dialog.frame.value(), 0)
        self.assertFalse(dialog.smoothing.isChecked())
        self.assertFalse(dialog.integrals.text())
        self.assertEqual(dialog.contour.count(), 0)
        self.assertEqual(dialog.results.times, [0, 0.01, 0.02, 0.03])
        medium = (self.root / name / "__medium.ini").read_text().splitlines()
        gamma = float(medium[2].split()[0])
        self.assertEqual(gamma, 1.4)
        for key, column, factor in (("p", 4, 1), ("r", 1, gamma)):
            dialog.quantity.setCurrentIndex(dialog.quantity.findData(key))
            for n in range(4):
                dialog.frame.setValue(n)
                self.app.processEvents()
                field, _ = dialog.canvas.figure.axes
                image, = field.images
                self.assertEqual(tuple(image.get_extent()), (0, 10, 0, 5))
                data = image.get_array()
                self.assertEqual(data.shape, (160, 320))
                self.assertEqual(data.mask.sum(), body_count)
                self.assertEqual(data.mask[115, 69], name == "nir05_p_320")
                self.assertEqual(image.get_clim(), (data.min(), data.max()))
                for axis, section, size in (("x", np.s_[79, :], 320),
                                            ("y", np.s_[:, 160], 160)):
                    path = self.root / name / "dat" / f"U({axis})_{n:5}.dat"
                    profile = np.loadtxt(path)[2:-2]
                    np.testing.assert_allclose(profile[:, 0], (np.arange(size) + 0.5) / 32,
                                               rtol=0, atol=5.1e-6)
                    gas = ~data.mask[section]
                    np.testing.assert_allclose(data.data[section][gas], profile[gas, column] / factor,
                                               rtol=1e-7, atol=0)
            if key == "p":
                self.snapshot(dialog, name)
        dialog.smoothing.click()
        dialog.quantity.setCurrentIndex(2)
        self.app.processEvents()
        self.assertTrue(dialog.integrals.isVisible())
        if name == "nir05_p_320":
            self.assertIn("Граней — 576, длина — 18 ", dialog.status.text())
            # Восемь прямых участков маски 05. Срезы задают газ со стороны
            # каждой стенки независимо от алгоритма поиска контуров FreeFlow.
            path = self.root / name / "grd/p_    3.grd"
            p = np.fromfile(path, dtype="<f4", offset=56).reshape(160, 320).astype(float)
            sides = (p[32, 65:97], p[33:97, 97], p[96, 97:161], p[96:32:-1, 160],
                     p[32, 161:193], p[33:129, 193], p[129, 192:64:-1], p[128:32:-1, 64])
            expected = np.concatenate(sides)
            steps = dialog._stairs.get_data()
            np.testing.assert_array_equal(steps.values, expected)
            np.testing.assert_array_equal(steps.edges, np.arange(577) / 32)
            a, b, c, d, e, f, g, h = (side.sum() for side in sides)
            fx = (d + h - b - f) / 32
            fy = (a + c + e - g) / 32
            self.assertIn(f"Среднее давление {expected.mean():.8g} ", dialog.integrals.text())
            self.assertIn(f"Fx = {fx:.8g} ", dialog.integrals.text())
            self.assertIn(f"Fy = {fy:.8g} ", dialog.integrals.text())
            self.snapshot(dialog, "p-contour")

    def test_switch_projects_and_compare_profiles(self):
        with ZipFile(ROOT / "docs/nir10/runs.zip") as archive:
            archive.extractall(self.root)
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        for name, count in (("quick-start", 1612), ("nir05_p_320", 8192)):
            project = ROOT / "examples" / f"{name}.json"
            with (
                patch.object(QMessageBox, "information"),
                patch.object(QMessageBox, "critical") as error,
            ):
                window._load_from_file(str(project))
                error.assert_not_called()
            self.assertEqual(window.current_project_path, str(project))
            self.assertFalse(window.command_service.undo_stack)
            self.assertFalse(window.command_service.redo_stack)

            # Проверки выполняются внутри модального exec. Возвращаем исключение в unittest.
            errors = []

            def inspect_dialog():
                dialog = self.app.activeModalWidget()
                try:
                    self.assertIsInstance(dialog, MusclResultsDialog)
                    self.check_run(dialog, name, count)
                except Exception as exc:
                    errors.append(exc)
                finally:
                    if dialog is not None:
                        dialog.close()

            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root / name)):
                QTimer.singleShot(0, inspect_dialog)
                window.actionMusclResults.trigger()
                self.app.processEvents()
            if errors:
                raise errors[0]
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(window.findChildren(MusclResultsDialog))
