"""Чтение локального набора полей MUSCL без привязки к проекту редактора."""

import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np


_HEADER = struct.Struct("<4shh6d")
_FIELD = re.compile(r"([pr])_ *([0-9]+)\.grd")


@dataclass(frozen=True)
class Grid:
    nx: int
    ny: int
    xmin: float
    xmax: float
    ymin: float
    ymax: float

    @property
    def spacing(self) -> tuple[float, float]:
        return ((self.xmax - self.xmin) / (self.nx - 1),
                (self.ymax - self.ymin) / (self.ny - 1))

    @property
    def extent(self) -> tuple[float, float, float, float]:
        """Границы ячеек по координатам крайних центров DSBB."""
        dx, dy = self.spacing
        return (self.xmin - dx / 2, self.xmax + dx / 2,
                self.ymin - dy / 2, self.ymax + dy / 2)


def _grid(path: Path) -> Grid:
    with path.open("rb") as stream:
        header = stream.read(_HEADER.size)
    if len(header) != _HEADER.size:
        raise ValueError(f"{path.name} — неполный заголовок DSBB.")
    magic, nx, ny, x0, x1, y0, y1, low, high = _HEADER.unpack(header)
    if magic != b"DSBB":
        raise ValueError(f"{path.name} — требуется двоичный формат DSBB.")
    grid = Grid(nx, ny, x0, x1, y0, y1)
    if (nx < 2 or ny < 2 or not x0 < x1 or not y0 < y1
            or not all(map(math.isfinite, grid.extent))):
        raise ValueError(f"{path.name} — неверные размеры или координаты сетки.")
    if not (math.isfinite(low) and math.isfinite(high) and low <= high):
        raise ValueError(f"{path.name} — неверный диапазон значений DSBB.")
    if path.stat().st_size != _HEADER.size + nx * ny * 4:
        raise ValueError(f"{path.name} — размер файла не соответствует сетке {nx} × {ny}.")
    return grid


def _values(path: Path, grid: Grid) -> np.ndarray:
    values = np.fromfile(path, dtype="<f4", offset=_HEADER.size)
    if values.size != grid.nx * grid.ny or not np.isfinite(values).all():
        raise ValueError(f"{path.name} — неполные данные или значения NaN/Inf.")
    return values.reshape(grid.ny, grid.nx)


def _times(path: Path) -> list[float]:
    times = []
    with path.open("rb") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                time = float(line.split()[0])
            except ValueError:
                raise ValueError(f"{path.name}, строка {line_no} — неверное время.") from None
            if not math.isfinite(time) or time < 0 or (times and time <= times[-1]):
                raise ValueError(
                    f"{path.name}, строка {line_no} — требуется неотрицательное "
                    "строго возрастающее время."
                )
            times.append(time)
    if not times or times[0] != 0:
        times.insert(0, 0.0)
    return times


class MusclResults:
    def __init__(self, directory: Path):
        self.directory = directory
        mask = directory / "ind_cell.grd"
        self.grid = _grid(mask)
        indices = _values(mask, self.grid)
        if not ((indices == 0) | (indices == 1)).all() or not indices.any():
            raise ValueError("ind_cell.grd — ожидаются коды 0 и 1 и хотя бы одна ячейка газа.")
        self.body = indices == 0
        self.times = _times(directory / "time_frame.dat")
        self.paths: dict[tuple[int, str], Path] = {}
        for path in (directory / "grd").iterdir():
            match = _FIELD.fullmatch(path.name)
            if not match:
                continue
            field, number = match.groups()
            frame = int(number)
            key = (frame, field)
            if key in self.paths:
                raise ValueError(f"{path.name} дублирует {self.paths[key].name}.")
            if frame >= len(self.times):
                raise ValueError(f"{path.name} — нет времени кадра в time_frame.dat.")
            if _grid(path) != self.grid:
                raise ValueError(f"{path.name} — сетка не совпадает с ind_cell.grd.")
            self.paths[key] = path

        for frame in range(len(self.times)):
            for field in ("p", "r"):
                if (frame, field) not in self.paths:
                    raise ValueError(f"В grd/ отсутствует поле {field} для кадра {frame}.")

    def field(self, frame: int, name: str) -> np.ma.MaskedArray:
        """Строка 0 соответствует нижнему ряду. Тело исключено из статистики."""
        path = self.paths[frame, name]
        if _grid(path) != self.grid:
            raise ValueError(f"{path.name} — сетка изменилась. Откройте расчет заново.")
        return np.ma.array(_values(path, self.grid), mask=self.body)
