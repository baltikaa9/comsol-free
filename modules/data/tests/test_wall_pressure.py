import csv
import os
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication

from src.dialogs.muscl_results_dialog import MusclResultsDialog
from src.services.muscl_results import Grid, MusclResults
from src.services.wall_pressure import wall_contours


def write_grid(path, values):
    header = struct.pack("<4shh6d", b"DSBB", 320, 160, 1/64, 10 - 1/64,
                         1/64, 5 - 1/64, values.min(), values.max())
    path.write_bytes(header + values.astype("<f4").tobytes())


def p_shape_reference():
    """Восемь сторон П-образного тела на сетке 320 × 160, без чтения маски."""
    corners = np.array([(2, 1), (3, 1), (3, 3), (5, 3), (5, 1),
                        (6, 1), (6, 4), (2, 4), (2, 1)]) + 1 / 32
    points = []
    cells = []
    for a, b in zip(corners[:-1], corners[1:], strict=True):
        length = np.linalg.norm(b - a)
        u, v = (b - a) / length
        for k in range(int(length * 32)):
            center = a + np.array([u, v]) * (k + 0.5) / 32
            points.append(center)
            cells.append(center + np.array([v, -u]) / 64)
    return np.array(points), np.array(cells)


class WallContourTest(unittest.TestCase):
    def test_integrals_on_solver_masks(self):
        # Эталоны испытания 05: площадь, периметр и длина вертикальных стенок.
        shapes = {"rect": (3, 8, 6), "g": (6, 14, 6), "p": (8, 18, 10)}
        archive = Path(__file__).resolve().parents[3] / "docs/nir05/runs.zip"
        with ZipFile(archive) as runs:
            for name, (area, perimeter, vertical) in shapes.items():
                for nx in (320, 640):
                    with self.subTest(shape=name, nx=nx):
                        data = runs.read(f"nir05_{name}_{nx}/ind_cell.grd")
                        body = np.frombuffer(data, dtype="<f4", offset=56).reshape(-1, nx) == 0
                        h = 10 / nx
                        grid = Grid(nx, nx // 2, h / 2, 10 - h / 2, h / 2, 5 - h / 2)
                        contour, = wall_contours(grid, body)
                        self.assertEqual(contour.distance[-1], perimeter)
                        # Для p = 20 + 2x - 3y сила на стенке равна (-2, 3) * площадь.
                        # Центр соседней газовой ячейки смещен на h/2 вдоль нормали.
                        y, x = (np.indices(body.shape) + 0.5) * h
                        field = np.ma.array(20 + 2 * x - 3 * y, mask=body)
                        result = contour.integrate(contour.sample(field))
                        self.assertAlmostEqual(result.force_x, -2 * area - vertical * h)
                        self.assertAlmostEqual(result.force_y, 3 * area + 1.5 * (perimeter - vertical) * h)

    def test_face_weights_and_pressure_direction(self):
        body = np.zeros((4, 5), bool)
        body[1, 1:3] = True
        contour, = wall_contours(Grid(5, 4, -3, 5, 1, 10), body)
        # Две нижние грани длиной 2, правая длиной 3, периметр 14.
        values = contour.integrate(np.array([2, 2, 5, 0, 0, 0], dtype=np.uint8))
        self.assertAlmostEqual(values.mean_pressure, 23 / 14)
        self.assertEqual((values.force_x, values.force_y), (-15, 8))
        for invalid in (np.zeros(5), np.full(6, np.nan), np.ma.masked_all(6)):
            with self.assertRaises(ValueError):
                contour.integrate(invalid)

    def test_pressure_from_inside_cavity(self):
        body = np.zeros((7, 7), bool)
        body[1:6, 1:6] = True
        body[2:5, 2:5] = False
        _, hole = wall_contours(Grid(7, 7, 0, 6, 0, 6), body)
        y, x = np.indices(body.shape)
        pressure = np.ma.array(20 + 2 * x - 3 * y, mask=body)
        values = hole.integrate(hole.sample(pressure))
        self.assertEqual(values.mean_pressure, 17)
        self.assertEqual((values.force_x, values.force_y), (12, -18))

    def test_p_shape_integrals_on_two_grids(self):
        for nx in (320, 640):
            with self.subTest(nx=nx):
                h = 10 / nx
                grid = Grid(nx, nx // 2, h / 2, 10 - h / 2, h / 2, 5 - h / 2)
                y, x = (np.indices((grid.ny, nx)) + 0.5) * h
                # Прямоугольник с вырезом из испытания 05, сдвиг модели 1/64.
                u, v = x - 1 / 64, y - 1 / 64
                body = (2 < u) & (u <= 6) & (1 < v) & (v <= 4)
                body &= ~((3 < u) & (u <= 5) & (v <= 3))
                contour, = wall_contours(grid, body)
                self.assertEqual(contour.distance[-1], 18)
                constant = np.ma.array(np.full_like(x, 7.25), mask=body)
                values = contour.integrate(contour.sample(constant))
                np.testing.assert_allclose(
                    [values.mean_pressure, values.force_x, values.force_y],
                    [7.25, 0, 0], atol=1e-12, rtol=0,
                )

                # Центр линии контура (4+h, 47/18+h), площадь тела 8.
                # Суммарная длина вертикальных граней 10, горизонтальных 8.
                linear = np.ma.array(20 + 2 * x - 3 * y, mask=body)
                values = contour.integrate(contour.sample(linear))
                np.testing.assert_allclose(
                    [values.mean_pressure, values.force_x, values.force_y],
                    [20 + 2 * (4 + h) - 3 * (47 / 18 + h), -16 - 10 * h, 24 + 12 * h],
                    atol=1e-12, rtol=0,
                )
                # При точных значениях на гранях смещение в газ отсутствует.
                xm, ym = contour.midpoints.T
                wall = contour.integrate(20 + 2 * xm - 3 * ym)
                np.testing.assert_allclose(
                    [wall.mean_pressure, wall.force_x, wall.force_y],
                    [values.mean_pressure, -16, 24], atol=1e-12, rtol=0,
                )

    def test_constant_and_linear_on_unequal_steps(self):
        grid = Grid(5, 4, -3, 5, 1, 10)
        body = np.zeros((4, 5), bool)
        body[1, 1:3] = True
        contour, = wall_contours(grid, body)
        self.assertFalse(contour.clockwise)
        np.testing.assert_array_equal(contour.vertices, [
            [-2, 2.5], [0, 2.5], [2, 2.5], [2, 5.5], [0, 5.5], [-2, 5.5], [-2, 2.5]
        ])
        np.testing.assert_array_equal(contour.s, [1, 3, 5.5, 8, 10, 12.5])
        np.testing.assert_array_equal(contour.gas, [
            [0, 1], [0, 2], [1, 3], [2, 2], [2, 1], [1, 0]
        ])
        y, x = np.indices(body.shape)
        pressure = np.ma.array(np.where(body, 999, 7.25), mask=body)
        np.testing.assert_array_equal(contour.sample(pressure), [7.25] * 6)
        pressure = np.ma.array(10 + 2 * (2 * x - 3) + 3 * (3 * y + 1), mask=body)
        np.testing.assert_array_equal(contour.sample(pressure), [11, 15, 28, 33, 29, 16])

    def test_hole_and_separate_body(self):
        grid = Grid(9, 6, 0, 8, 0, 5)
        body = np.zeros((6, 9), bool)
        body[1:4, 1:4] = True
        body[2, 2] = False
        body[4, 7] = True
        outer, hole, other = wall_contours(grid, body)
        self.assertEqual([c.clockwise for c in (outer, hole, other)], [False, True, False])
        np.testing.assert_array_equal(hole.gas, [[2, 2]] * 4)
        self.assertEqual([c.distance[-1] for c in (outer, hole, other)], [12, 4, 4])

    def test_no_false_closure_at_border_or_diagonal_contact(self):
        grid = Grid(8, 6, 0, 7, 0, 5)
        body = np.zeros((6, 8), bool)
        self.assertEqual(wall_contours(grid, body), [])
        body[0:2, 1] = True
        body[2, 3] = body[3, 4] = True
        for mask in (body, body[::-1]):
            self.assertEqual(wall_contours(grid, mask), [])
        body[4, 6] = True
        valid, = wall_contours(grid, body)
        self.assertEqual(valid.distance[-1], 4)


class WallPressureResultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        grd = self.root / "grd"
        grd.mkdir()
        (self.root / "time_frame.dat").write_text("0.01\n0.02\n0.03\n")
        body = np.zeros((160, 320), bool)
        body[33:129, 65:97] = True
        body[97:129, 65:193] = True
        body[33:129, 161:193] = True
        write_grid(self.root / "ind_cell.grd", ~body)
        y, x = (np.indices(body.shape) + 0.5) / 32
        for frame in range(4):
            pressure = np.where(body, 999, 7 + frame + 2 * x + 3 * y)
            write_grid(grd / f"p_{frame:5}.grd", pressure)
            write_grid(grd / f"r_{frame:5}.grd", np.ones_like(x))
        self.results = MusclResults(self.root)

    def test_p_shape_all_faces(self):
        r = self.results
        contour, = wall_contours(r.grid, r.body)
        points, cells = p_shape_reference()
        np.testing.assert_array_equal(contour.midpoints, points)
        np.testing.assert_array_equal(contour.distance, np.arange(577) / 32)
        np.testing.assert_array_equal((contour.gas[:, ::-1] + 0.5) / 32, cells)
        self.assertEqual(len(np.unique(cells, axis=0)), 574)
        y, x = (np.indices(r.body.shape) + 0.5) / 32
        linear = 10 + 2 * cells[:, 0] + 3 * cells[:, 1]
        for field, expected in (
            (np.full_like(x, 7.25), np.full(576, 7.25)),
            (10 + 2 * x + 3 * y, linear),
        ):
            field[r.body] = 999
            np.testing.assert_array_equal(contour.sample(np.ma.array(field, mask=r.body)), expected)
        wall = 10 + 2 * points[:, 0] + 3 * points[:, 1]
        np.testing.assert_array_equal(np.unique(linear - wall), np.array([-3, -2, 2, 3]) / 64)
        np.testing.assert_array_equal(contour.sample(r.field(3, "p")), linear)

    def test_different_contours_and_empty_mask(self):
        r = self.results
        r.body[:] = False
        empty = MusclResultsDialog(r)
        self.addCleanup(empty.deleteLater)
        empty.quantity.setCurrentIndex(2)
        self.assertIn("Нет замкнутых контуров", empty.status.text())
        self.assertTrue(empty.integrals.isHidden())
        self.assertFalse(empty.csv_button.isEnabled())
        r.body[3, 5] = True
        r.body[8, 6:8] = True
        dialog = MusclResultsDialog(r)
        self.addCleanup(dialog.deleteLater)
        dialog.quantity.setCurrentIndex(2)
        self.assertEqual(len(dialog.pressure), 4)
        first = dialog.integrals.text()
        dialog.contour.setCurrentIndex(1)
        self.assertEqual(len(dialog.pressure), 6)
        self.assertNotEqual(dialog.integrals.text(), first)
        dialog.frame.setValue(1)
        self.assertEqual(dialog.contour.currentIndex(), 1)
        self.assertEqual(dialog.graph.get_xlim(), (0, 6 / 32))

    def test_plot_selection_export_and_failed_frame(self):
        dialog = MusclResultsDialog(self.results)
        self.addCleanup(dialog.deleteLater)
        dialog.smoothing.click()
        dialog.quantity.setCurrentIndex(2)
        graph = dialog.graph
        self.assertFalse(dialog.integrals.isHidden())
        self.assertIn("Среднее давление 22.989583", dialog.integrals.text())
        dialog._select_face(SimpleNamespace(inaxes=graph, xdata=0.01))
        dialog.frame.setValue(3)
        self.assertIs(dialog.graph, graph)
        self.assertFalse(dialog.markers)
        np.testing.assert_array_equal(dialog._stairs.get_data().values, dialog.pressure)
        self.assertLess(graph.get_ylim()[0], dialog.pressure.min())
        self.assertGreater(graph.get_ylim()[1], dialog.pressure.max())
        dialog.canvas.draw()
        self.assertTrue(dialog.smoothing.isHidden())
        self.assertEqual(dialog.graph.get_xlim(), (0, 18))
        dialog._select_face(SimpleNamespace(inaxes=dialog.graph, xdata=0.01))
        self.assertIn("s = 0.015625", dialog.status.text())
        dialog._select_face(SimpleNamespace(inaxes=dialog.wall_map, xdata=2.03125, ydata=1.046875))
        self.assertIn("Грань 576 ", dialog.status.text())
        self.assertIn("Среднее давление 25.989583", dialog.integrals.text())
        self.assertIn("Fx = -16.3125", dialog.integrals.text())
        self.assertIn("Fy = -24.375", dialog.integrals.text())
        for extension, button in (("csv", dialog.csv_button), ("png", dialog.png_button)):
            path = self.root / f"result.{extension}"
            with patch("src.dialogs.muscl_results_dialog.QFileDialog.getSaveFileName",
                       return_value=(str(path), "")):
                button.click()
            if extension == "csv":
                with path.open() as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), 576)
                self.assertEqual(rows[-1]["t"], "0.03")
                points, cells = p_shape_reference()
                for key, expected in (("x", points[:, 0]), ("y", points[:, 1]),
                                      ("s", (np.arange(576) + 0.5) / 32),
                                      ("p", 10 + 2 * cells[:, 0] + 3 * cells[:, 1])):
                    np.testing.assert_array_equal([float(row[key]) for row in rows], expected)
            else:
                self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
        self.results.paths[2, "p"].unlink()
        dialog.frame.setValue(2)
        self.assertFalse(dialog.canvas.figure.axes)
        self.assertIsNone(dialog.pressure)
        self.assertEqual(dialog.integrals.text(), "")
        self.assertTrue(dialog.integrals.isHidden())
        self.assertFalse(dialog.csv_button.isEnabled())
        self.assertFalse(dialog.png_button.isEnabled())
        dialog.quantity.setCurrentIndex(1)
        dialog.canvas.draw()
        self.assertEqual(dialog.canvas.figure.axes[1].get_title(), "ρ/ρ₀ [1]")
