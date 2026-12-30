"""Схема контура и распределение давления в расчетных единицах."""

import numpy as np
from matplotlib.colors import ListedColormap
from matplotlib.figure import Figure

from src.services.muscl_results import MusclResults
from src.services.wall_pressure import WallContour


def draw_pressure(figure: Figure, results: MusclResults, frame: int, number: int,
                  contour: WallContour, pressure: np.ndarray):
    grid = results.grid
    boundary, graph = figure.subplots(1, 2, width_ratios=(1, 1.8))
    direction = "по часовой стрелке" if contour.clockwise else "против часовой стрелки"
    figure.suptitle(
        f"Давление у стенки   ·   контур {number}   ·   {grid.nx} × {grid.ny}"
        f"   ·   кадр {frame}   ·   t = {results.times[frame]:g} расч. ед."
    )
    boundary.imshow(results.body, origin="lower", extent=grid.extent, interpolation="nearest",
                    cmap=ListedColormap(["white", "#e0e5ea"]), vmin=0, vmax=1)
    vertices = contour.vertices
    pad = 0.15 * np.ptp(vertices, axis=0).max()
    boundary.set(xlim=(vertices[:, 0].min() - pad, vertices[:, 0].max() + pad),
                 ylim=(vertices[:, 1].min() - pad, vertices[:, 1].max() + pad),
                 xlabel="x, расч. ед.", ylabel="y, расч. ед.")
    boundary.set_title(f"Обход {direction}", fontsize=10)
    distance = contour.distance
    # Разделы проходят по вершинам, чтобы цвет грани был однозначным.
    cuts = np.linspace(0, len(pressure), 5, dtype=int)
    colors = ("#007a79", "#ca620a", "#7849af", "#2366b1")
    for a, b, color in zip(cuts[:-1], cuts[1:], colors, strict=True):
        boundary.plot(*vertices[a:b + 1].T, color=color, lw=3, solid_capstyle="butt")
        graph.axvspan(distance[a], distance[b], color=color, alpha=0.09)
        graph.plot([distance[a], distance[b]], [1, 1], color=color, lw=3,
                   transform=graph.get_xaxis_transform(), clip_on=False, solid_capstyle="butt")
    boundary.plot(*vertices[0], "o", color="#192a40", ms=6)
    boundary.annotate("s = 0", vertices[0], xytext=(0, -14), textcoords="offset points",
                      ha="center", fontsize=9)
    graph.stairs(pressure, distance, baseline=None, color="#192a40", lw=1.5)
    graph.set(xlim=(0, distance[-1]), xlabel="s, расч. ед.", ylabel="p, расч. ед.")
    graph.grid(axis="y", alpha=0.3)
    graph.spines["top"].set_visible(False)
    return boundary, graph
