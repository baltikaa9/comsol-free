"""Давление вдоль замкнутых границ маски MUSCL."""

import csv
from dataclasses import dataclass
from math import fsum
from pathlib import Path

import numpy as np

from src.services.muscl_results import Grid


@dataclass(frozen=True)
class PressureIntegrals:
    """Давление и сила газа на тело на единицу глубины в расчетных единицах."""

    mean_pressure: float
    force_x: float
    force_y: float


@dataclass(frozen=True)
class WallContour:
    vertices: np.ndarray  # (x, y), последняя вершина совпадает с первой
    distance: np.ndarray  # s в вершинах
    gas: np.ndarray  # (j, i) по одной газовой ячейке на грань
    clockwise: bool

    @property
    def midpoints(self) -> np.ndarray:
        return (self.vertices[:-1] + self.vertices[1:]) / 2

    @property
    def s(self) -> np.ndarray:
        return (self.distance[:-1] + self.distance[1:]) / 2

    def sample(self, pressure: np.ma.MaskedArray) -> np.ndarray:
        values = pressure[tuple(self.gas.T)]
        if np.ma.is_masked(values) or not np.isfinite(values).all():
            raise ValueError("Проверьте давление и маску в газовых ячейках у стенки.")
        return np.asarray(values, dtype=float)

    def integrate(self, pressure: np.ndarray) -> PressureIntegrals:
        """Интегралы ступенчатого p(s) на одном замкнутом контуре."""
        dx, dy = np.diff(self.vertices, axis=0).T
        if pressure.shape != dx.shape or np.ma.is_masked(pressure) or not np.isfinite(pressure).all():
            raise ValueError("Укажите по одному конечному значению давления на каждую грань.")
        pressure = np.asarray(pressure, dtype=float)
        lengths = np.hypot(dx, dy)
        mean = fsum(pressure * lengths) / fsum(lengths)
        # Газ справа от направления обхода, поэтому n ds = (dy, -dx).
        # На замкнутом контуре постоянная часть давления не создает силы.
        excess = pressure - pressure[0]
        return PressureIntegrals(mean, fsum(-excess * dy), fsum(excess * dx))


def wall_contours(grid: Grid, body: np.ndarray) -> list[WallContour]:
    """Обход с телом слева. Открытые и разветвленные цепочки пропускаются."""
    if body.shape != (grid.ny, grid.nx):
        raise ValueError("Размер маски не совпадает с сеткой.")

    # Вершины храним как (j, i), чтобы начать обход снизу слева.
    # Для каждой грани запоминаем конечную вершину и газ справа.
    edges = {}
    ambiguous = set()

    def add_edge(start, end, gas):
        if start in edges:
            # При диагональном касании из вершины выходят две грани.
            ambiguous.add(start)
        edges[start] = (end, gas)

    for j, i in zip(*np.nonzero(body[1:] != body[:-1]), strict=True):
        left, right = (j + 1, i), (j + 1, i + 1)
        if body[j + 1, i]:
            add_edge(left, right, (j, i))
        else:
            add_edge(right, left, (j + 1, i))

    for j, i in zip(*np.nonzero(body[:, 1:] != body[:, :-1]), strict=True):
        bottom, top = (j, i + 1), (j + 1, i + 1)
        if body[j, i]:
            add_edge(bottom, top, (j, i + 1))
        else:
            add_edge(top, bottom, (j, i))

    x0, _, y0, _ = grid.extent
    dx, dy = grid.spacing
    contours = []
    for start in sorted(edges):
        if start not in edges:
            continue
        path = [start]
        cells = []
        while path[-1] in edges and path[-1] not in ambiguous:
            end, gas = edges.pop(path[-1])
            path.append(end)
            cells.append(gas)
        if not cells or path[-1] != start:
            continue
        nodes = np.array(path)[:, ::-1]
        vertices = nodes * (dx, dy) + (x0, y0)
        lengths = np.where(np.diff(nodes[:, 0]) != 0, dx, dy)
        distance = np.r_[0.0, np.cumsum(lengths)]
        # В нижней левой вершине внешняя граница идет вправо, внутренняя вверх.
        clockwise = bool(path[1][0] > start[0])
        contours.append(WallContour(vertices, distance, np.array(cells), clockwise))
    return contours


def save_pressure_csv(path: Path, grid: Grid, frame: int, time: float, number: int,
                      contour: WallContour, pressure: np.ndarray) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("nx", "ny", "frame", "t", "contour", "face", "s_begin", "s_end",
                         "s", "x", "y", "i_gas", "j_gas", "x_gas", "y_gas", "p"))
        dx, dy = grid.spacing
        for k, (s, (x, y), (j, i), p) in enumerate(zip(
            contour.s, contour.midpoints, contour.gas, pressure, strict=True
        )):
            writer.writerow((grid.nx, grid.ny, frame, time, number, k + 1,
                             *contour.distance[k:k + 2], s, x, y, i, j,
                             grid.xmin + i * dx, grid.ymin + j * dy, p))
