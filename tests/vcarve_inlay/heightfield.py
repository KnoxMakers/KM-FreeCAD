# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Height fields for checking cuts: the surface a cone-tipped or flat tool leaves after following
a path, and the ideal V-carve surface of a face, both sampled on a grid."""

import math

import numpy
from matplotlib.path import Path as MplPath

import FreeCAD


class Grid:
    def __init__(self, xmin, ymin, xmax, ymax, cell):
        self.cell = cell
        self.xs = numpy.arange(xmin, xmax + cell / 2, cell)
        self.ys = numpy.arange(ymin, ymax + cell / 2, cell)
        self.X, self.Y = numpy.meshgrid(self.xs, self.ys)


def _pathPoints(path, step):
    """Tool tip positions along the feed moves of path, at most step apart."""
    points = []
    pos = FreeCAD.Vector(0, 0, 0)
    for cmd in path.Commands:
        if cmd.Name not in ("G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03"):
            continue
        p = cmd.Parameters
        end = FreeCAD.Vector(p.get("X", pos.x), p.get("Y", pos.y), p.get("Z", pos.z))
        if cmd.Name in ("G0", "G00"):
            pos = end
            continue
        points.extend(_movePoints(cmd.Name, p, pos, end, step))
        pos = end
    return points


def _movePoints(name, params, start, end, step):
    """Points along one feed move. Arcs are swept here from I/J: Path.Geom.edgeForCmd takes a
    short arc of small radius for a half circle (its half-circle test is absolute, not relative to
    the radius)."""
    if name in ("G1", "G01"):
        count = max(1, int(math.ceil((end - start).Length / step)))
        return [start + (end - start) * (k / count) for k in range(count + 1)]
    cx, cy = start.x + params.get("I", 0.0), start.y + params.get("J", 0.0)
    a0 = math.atan2(start.y - cy, start.x - cx)
    a1 = math.atan2(end.y - cy, end.x - cx)
    sweep = a1 - a0
    if name in ("G2", "G02"):
        sweep = sweep if sweep < 0 else sweep - 2 * math.pi
    else:
        sweep = sweep if sweep > 0 else sweep + 2 * math.pi
    radius = math.hypot(start.x - cx, start.y - cy)
    count = max(1, int(math.ceil(abs(sweep) * radius / step)))
    points = []
    for k in range(count + 1):
        t = k / count
        a = a0 + sweep * t
        z = start.z + (end.z - start.z) * t
        points.append(FreeCAD.Vector(cx + radius * math.cos(a), cy + radius * math.sin(a), z))
    return points


def cut(grid, path, top, radius, scale, tipRadius=0.0):
    """cut(grid, path, top, radius, scale, tipRadius) ... the surface Z left in a block whose top is
    top by a tool of radius following path: flat out to tipRadius, then rising 1 / scale per unit
    of radius (scale 0 for a flat end mill)."""
    surface = numpy.full(grid.X.shape, float(top))
    x0, y0 = grid.xs[0], grid.ys[0]
    for p in _pathPoints(path, grid.cell / 2):
        if p.z >= top:
            continue
        # the cone rises out of the block at this radius; past it the tool cuts nothing
        r = min(radius, tipRadius + (top - p.z) / scale) if scale else radius
        reach = int(math.ceil(r / grid.cell)) + 1
        i = int(round((p.x - x0) / grid.cell))
        j = int(round((p.y - y0) / grid.cell))
        i0, i1 = max(0, i - reach), min(len(grid.xs), i + reach + 1)
        j0, j1 = max(0, j - reach), min(len(grid.ys), j + reach + 1)
        if i0 >= i1 or j0 >= j1:
            continue
        d = numpy.hypot(grid.X[j0:j1, i0:i1] - p.x, grid.Y[j0:j1, i0:i1] - p.y)
        z = p.z + numpy.maximum(d - tipRadius, 0.0) * scale
        z[d > radius] = top
        window = surface[j0:j1, i0:i1]
        numpy.minimum(window, z, out=window)
    return surface


def _polygons(face, deflection):
    return [[(v.x, v.y) for v in w.discretize(Deflection=deflection)] for w in face.Wires]


def inside(grid, faces, deflection=0.01):
    """inside(grid, faces) ... mask of grid points inside any of faces."""
    pts = numpy.column_stack([grid.X.ravel(), grid.Y.ravel()])
    mask = numpy.zeros(len(pts), dtype=bool)
    for face in faces:
        polys = _polygons(face, deflection)
        inner = MplPath(polys[0]).contains_points(pts)
        for hole in polys[1:]:
            inner &= ~MplPath(hole).contains_points(pts)
        mask |= inner
    return mask.reshape(grid.X.shape)


def boundaryDistance(grid, faces, deflection=0.01):
    """boundaryDistance(grid, faces) ... distance from each grid point to the nearest edge of
    faces."""
    best = numpy.full(grid.X.shape, numpy.inf)
    for face in faces:
        for poly in _polygons(face, deflection):
            for (ax, ay), (bx, by) in zip(poly, poly[1:]):
                dx, dy = bx - ax, by - ay
                length2 = dx * dx + dy * dy
                if length2 == 0:
                    continue
                t = numpy.clip(((grid.X - ax) * dx + (grid.Y - ay) * dy) / length2, 0, 1)
                d = numpy.hypot(grid.X - (ax + t * dx), grid.Y - (ay + t * dy))
                numpy.minimum(best, d, out=best)
    return best
