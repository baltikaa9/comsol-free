import os
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication, QSlider

from src.dialogs.muscl_results_dialog import MusclResultsDialog
from src.main_window import MainWindow
from src.services.muscl_results import MusclResults


def write_grid(path, values, x0=1):
    path.write_bytes(struct.pack(
        "<4shh6d6f", b"DSBB", 3, 2, x0, 5, -2, 1, 0, 999, *values
    ))


class MusclResultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.grd = self.root / "grd"
        self.grd.mkdir()
        self.log = self.root / "time_frame.dat"
        self.log.write_text("0.02 1 2 3\n0.035 4 5 6\n")
        self.mask = self.root / "ind_cell.grd"
        write_grid(self.mask, [1, 0, 1, 1, 1, 1])
        for frame in (2, 0, 1):
            write_grid(self.grd / f"p_{frame:5}.grd", [1, 999, 3, 11, 12, 13 + frame])
            write_grid(self.grd / f"r_{frame}.grd", [4, 999, 6, 14, 15, 16 + frame])

    def test_asymmetric_grid_and_controls(self):
        results = MusclResults(self.root)
        self.assertEqual(results.times, [0, 0.02, 0.035])
        dialog = MusclResultsDialog(results)
        self.addCleanup(dialog.deleteLater)
        dialog.canvas.draw()
        image, = dialog.canvas.figure.axes[0].images
        field, scale = dialog.canvas.figure.axes
        self.assertEqual(field.get_xlabel(), "x, расч. ед.")
        self.assertEqual(field.get_ylabel(), "y, расч. ед.")
        self.assertEqual(scale.get_title(), "p, расч. ед.")
        self.assertEqual(image.origin, "lower")
        self.assertEqual(tuple(image.get_extent()), (0, 6, -3.5, 2.5))
        self.assertEqual(image.get_clim(), (1, 13))
        np.testing.assert_array_equal(image.get_array().filled(-1), [[1, -1, 3], [11, 12, 13]])
        self.assertEqual(dialog.time.text(), "t = 0 расч. ед.")
        dialog.frame.setValue(2)
        dialog.quantity.setCurrentIndex(1)
        self.assertEqual(dialog.time.text(), "t = 0.035 расч. ед.")
        image, = dialog.canvas.figure.axes[0].images
        self.assertEqual(image.get_array()[1, 2], 18)
        self.assertEqual(dialog.canvas.figure.axes[1].get_title(), "ρ/ρ₀ [1]")
        (self.grd / "r_1.grd").unlink()
        dialog.frame.setValue(1)
        self.assertFalse(dialog.canvas.figure.axes)
        self.assertIn("r_1.grd", dialog.status.text())

    def test_smoothing_preserves_body_pixels_and_gas_range(self):
        dialog = MusclResultsDialog(MusclResults(self.root))
        self.addCleanup(dialog.deleteLater)

        def render():
            dialog.canvas.draw()
            return np.asarray(dialog.canvas.buffer_rgba())[:, :, :3].copy()

        self.assertFalse(dialog.smoothing.isChecked())
        original = render()
        dialog.smoothing.click()
        smooth = render()
        self.assertFalse(np.array_equal(original, smooth))
        body = (original == 170).all(axis=2)
        self.assertTrue(body.any())
        np.testing.assert_array_equal(body, (smooth == 170).all(axis=2))
        field, mask = dialog.canvas.figure.axes[0].images
        self.assertEqual(field.get_interpolation(), "bilinear")
        self.assertEqual(mask.get_interpolation(), "nearest")
        self.assertEqual(field.get_clim(), (1, 13))
        self.assertLessEqual(field.get_array().max(), 13)
        dialog.smoothing.click()
        np.testing.assert_array_equal(render(), original)
        dialog.smoothing.click()
        dialog.frame.setValue(2)
        dialog.quantity.setCurrentIndex(1)
        field, mask = dialog.canvas.figure.axes[0].images
        self.assertEqual(field.get_interpolation(), "bilinear")
        self.assertEqual(field.get_clim(), (4, 18))

    def test_fixed_plot_bounds_for_constant_and_fractional_scales(self):
        write_grid(self.grd / "p_    0.grd", [1] * 6)
        write_grid(self.grd / "p_    2.grd", [0.01, 999, 0.02, 0.03, 0.04, 0.05])
        dialog = MusclResultsDialog(MusclResults(self.root))
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        initial = None
        for frame in (0, 1, 2, 0):
            dialog.frame.setValue(frame)
            self.app.processEvents()
            dialog.canvas.draw()
            field, scale = dialog.canvas.figure.axes
            bounds = (field.bbox.bounds, scale.bbox.bounds)
            if initial is None:
                initial = bounds
            self.assertEqual(bounds, initial)
            if frame == 0:
                self.assertEqual([tick.get_text() for tick in scale.get_yticklabels()], ["1"])
        dialog.close()

    def test_field_updates_while_dragging(self):
        dialog = MusclResultsDialog(MusclResults(self.root))
        self.addCleanup(dialog.deleteLater)
        slider = dialog.findChild(QSlider)
        slider.setSliderDown(True)
        for frame, time in [(1, "0.02"), (2, "0.035"), (0, "0")]:
            slider.setSliderPosition(frame)
            self.assertTrue(slider.isSliderDown())
            self.assertEqual(dialog.frame.value(), frame)
            self.assertEqual(dialog.time.text(), f"t = {time} расч. ед.")
            image, = dialog.canvas.figure.axes[0].images
            self.assertEqual(image.get_array()[1, 2], 13 + frame)
        slider.setSliderDown(False)

    def test_revisit_restores_pixels_and_detects_replaced_field(self):
        dialog = MusclResultsDialog(MusclResults(self.root))
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        canvas = dialog.canvas
        axes = canvas.figure.axes[0]

        def visit(frame):
            dialog.frame.setValue(frame)
            self.app.processEvents()
            return np.asarray(canvas.buffer_rgba()).copy()

        first = visit(1)
        self.assertFalse(np.array_equal(first, visit(2)))
        self.assertIs(axes, canvas.figure.axes[0])
        with patch.object(canvas.figure, "draw", wraps=canvas.figure.draw) as draw:
            np.testing.assert_array_equal(visit(1), first)
            draw.assert_not_called()
        visit(2)
        write_grid(self.grd / "p_    1.grd", [5] * 6)
        self.assertFalse(np.array_equal(visit(1), first))
        self.assertEqual(axes.images[0].get_clim(), (5, 5))
        dialog.resize(780, 500)
        self.app.processEvents()
        resized = visit(2)
        canvas.draw()
        np.testing.assert_array_equal(resized, np.asarray(canvas.buffer_rgba()))
        dialog.close()

    def test_rapid_changes_keep_last_frame(self):
        dialog = MusclResultsDialog(MusclResults(self.root))
        self.addCleanup(dialog.deleteLater)
        canvas = dialog.canvas
        for n in (1, 2, 0, 2):
            dialog.frame.setValue(n)
        self.app.processEvents()
        last = np.asarray(canvas.buffer_rgba()).copy()
        dialog.frame.setValue(1)
        self.app.processEvents()
        self.assertFalse(np.array_equal(last, np.asarray(canvas.buffer_rgba())))
        dialog.frame.setValue(2)
        self.app.processEvents()
        np.testing.assert_array_equal(last, np.asarray(canvas.buffer_rgba()))

    def test_explicit_zero(self):
        self.log.write_text("0\n0.01\n0.02\n")
        self.assertEqual(MusclResults(self.root).times, [0, 0.01, 0.02])

    def test_bad_or_missing_times(self):
        for log in ("bad", "nan", "-1", "0.1\n0.1", "0.2\n0.1", "0.01", ""):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "time_frame.dat"):
                self.log.write_text(log)
                MusclResults(self.root)

    def test_missing_and_duplicate_fields(self):
        duplicate = self.grd / "r_    1.grd"
        write_grid(duplicate, range(6))
        with self.assertRaisesRegex(ValueError, "дублирует"):
            MusclResults(self.root)
        duplicate.unlink()
        (self.grd / "r_1.grd").unlink()
        with self.assertRaisesRegex(ValueError, "поле r для кадра 1"):
            MusclResults(self.root)

    def test_incompatible_or_damaged_grid(self):
        path = self.grd / "p_    2.grd"
        write_grid(path, range(6), x0=2)
        with self.assertRaisesRegex(ValueError, "сетка"):
            MusclResults(self.root)
        data = path.read_bytes()
        for bad in (data[:10], b"DSAA" + data[4:], data[:-1], data + b"x"):
            path.write_bytes(bad)
            with self.assertRaisesRegex(ValueError, path.name):
                MusclResults(self.root)
        write_grid(path, [1, 2, 3, 4, 5, np.nan])
        with self.assertRaisesRegex(ValueError, "NaN"):
            MusclResults(self.root).field(2, "p")

    def test_bad_mask(self):
        for code in (0, 2, 0.5):
            write_grid(self.mask, [code] * 6)
            with self.assertRaisesRegex(ValueError, "ind_cell"):
                MusclResults(self.root)

    def test_open_from_toolbar(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        with (
            patch("src.main_window.QFileDialog.getExistingDirectory", return_value=str(self.root)),
            patch.object(MusclResultsDialog, "exec") as show,
            patch("src.main_window.QMessageBox.warning") as warning,
        ):
            window.actionMusclResults.trigger()
            show.assert_called_once()
            self.log.unlink()
            window.actionMusclResults.trigger()
            warning.assert_called_once()
            self.assertIn("time_frame.dat", warning.call_args.args[2])


class QuickStartResultsTest(unittest.TestCase):
    def test_saved_profiles(self):
        runs = Path(__file__).resolve().parents[3] / "muscl_test/quick-start.results"
        directory = runs / "2026-12-30_17-54-31_78d95ed9"
        if not directory.is_dir():
            self.skipTest("Локальный контрольный расчет quick-start отсутствует")
        results = MusclResults(directory)
        self.assertEqual(results.times, [0, 0.01, 0.02, 0.03])
        self.assertEqual(results.grid.extent, (0, 10, 0, 5))
        self.assertEqual(results.body.shape, (160, 320))
        self.assertEqual(results.body.sum(), 1612)
        self.assertTrue(results.body[48, 96])
        self.assertFalse(results.body[111, 96])

        # MUSCL добавляет к профилям по две фиктивные ячейки с каждой стороны.
        # В GRD плотность разделена на gamma0 из __medium.ini.
        for frame in range(4):
            pressure = results.field(frame, "p")
            density = results.field(frame, "r")
            for axis, section, size in (
                ("x", np.s_[79, :], 320),
                ("y", np.s_[:, 160], 160),
            ):
                path = directory / "dat" / f"U({axis})_{frame:5}.dat"
                profile = np.loadtxt(path)[2:-2]
                centers = (np.arange(size) + 0.5) / 32
                np.testing.assert_allclose(profile[:, 0], centers, atol=5.1e-6)
                np.testing.assert_allclose(pressure.data[section], profile[:, 4], rtol=1e-7)
                np.testing.assert_allclose(density.data[section], profile[:, 1] / 1.4, rtol=1e-7)
