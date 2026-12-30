"""Проверка сохраненных масок или одного нового расчета MUSCL."""

import argparse
import struct
from pathlib import Path
from zipfile import ZipFile

import numpy as np


HEADER = struct.Struct("<4shh6d")
FORMS = ("rect", "g", "p")


def check(form: str, nx: int, data: bytes) -> bool:
    magic, width, height, *limits = HEADER.unpack_from(data)
    ny = nx // 2
    h = 10 / nx
    centers = [h / 2, 10 - h / 2, h / 2, 5 - h / 2]
    if (magic, width, height) != (b"DSBB", nx, ny) or limits[:4] != centers:
        raise ValueError("Проверьте размер и координаты сетки DSBB")
    codes = np.frombuffer(data, dtype="<f4", offset=HEADER.size).reshape(ny, nx)

    # Эталон задается внешним прямоугольником и единственным вырезом.
    # Координаты двоично точные для обеих сеток.
    x = (np.arange(nx) + 0.5) * h - 1 / 64
    y = (np.arange(ny)[:, None] + 0.5) * h - 1 / 64
    right = 3 if form == "rect" else 6
    outer = (2 < x) & (x <= right) & (1 < y) & (y <= 4)
    notch = outer & (3 < x) & (x <= (5 if form == "p" else 6)) & (y <= 3)
    expected = outer & ~notch
    overlap = outer & (y > 3) & ((x <= 3) | ((form == "p") & (x > 5)))
    if form == "rect":
        overlap[:] = False

    actual = codes == 0
    wrong = codes != np.where(expected, 0, 1)
    # Грани между соседними ячейками эталонного тела.
    internal = np.count_nonzero(
        expected[:, :-1] & expected[:, 1:] & (actual[:, :-1] != actual[:, 1:])
    ) + np.count_nonzero(
        expected[:-1, :] & expected[1:, :] & (actual[:-1, :] != actual[1:, :])
    )
    print(f"{form} {nx}×{ny}  тело (эталон/факт) {expected.sum()}/{actual.sum()}  "
          f"газ в выемке {np.sum(notch & (codes == 1))}/{notch.sum()}  "
          f"тело в перекрытиях {np.sum(overlap & actual)}/{overlap.sum()}  "
          f"ложные внутренние грани {internal}  расхождения {wrong.sum()}")
    for j, i in np.argwhere(wrong):
        print(f"  i={i}, j={j}, x={(i + .5)*h}, y={(j + .5)*h}, "
              f"ожидалось {int(not expected[j, i])}, получено {codes[j, i]}")
    return not wrong.any()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--form", choices=FORMS)
    parser.add_argument("--nx", type=int, choices=(320, 640))
    parser.add_argument("--mask", type=Path)
    args = parser.parse_args()
    if any(vars(args).values()):
        if not all(vars(args).values()):
            parser.error("Укажите вместе --form, --nx и --mask")
        ok = check(args.form, args.nx, args.mask.read_bytes())
    else:
        ok = True
        with ZipFile(Path(__file__).with_name("runs.zip")) as runs:
            for form in FORMS:
                for nx in (320, 640):
                    data = runs.read(f"nir05_{form}_{nx}/ind_cell.grd")
                    ok &= check(form, nx, data)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
