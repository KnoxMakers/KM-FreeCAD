# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Geometry for a flat-bottom V-carve: the flat area, the medial axis cut back to where the bit
reaches the flat depth, and the floor pocket. All offsets go through Path.Area; OCC's
makeOffset2D fails once an inset splits a face in two."""

import FreeCAD
import Part
import Path

from PathScripts import PathUtils

# Path.Area enum values (AreaParams.h)
AREA_DIFFERENCE = 1
AREA_INTERSECTION = 2
POCKET_ZIGZAG = 1
POCKET_OFFSET = 2

# bisection steps to place the point where the inscribed radius crosses the flat radius
CROSSING_STEPS = 30


def _area(shape):
    area = Path.Area()
    # the shape's own plane: PathUtils.makeWorkplane sits 1e-7 below a face with B-spline edges,
    # and Area then skips the face as not coplanar
    area.setPlane(shape.Faces[0] if shape.Faces else shape.Wires[0])
    area.add(shape)
    return area


def offset(shape, distance):
    """offset(shape, distance) ... the faces of shape grown by distance (negative shrinks)."""
    return _area(shape).makeOffset(offset=distance)


def difference(shape, minus):
    """difference(shape, minus) ... the faces of shape with the faces of minus taken out."""
    if minus.isNull() or not minus.Faces:
        return shape
    area = _area(shape)
    area.add(minus, op=AREA_DIFFERENCE)
    return area.getShape()


def rest(shape, clearedAreas, diameter):
    """rest(shape, clearedAreas, diameter) ... what a tool of diameter still has to cut of the
    faces of shape once clearedAreas (Path.Area) are cut, or None if nothing; CAM's own rest
    machining."""
    restArea = _area(shape).getRestArea(clearedAreas, diameter)
    wires = [] if restArea is None else restArea.getShape().Wires
    # Area hands back outlines; an outline inside another is a hole
    return Part.makeFace(wires, "Part::FaceMakerBullseye") if wires else None


def farthestInside(region, shape):
    """farthestInside(region, shape) ... how far the faces of region reach in from the edges of
    shape."""
    lo, hi = 0.0, shape.BoundBox.DiagonalLength
    for _ in range(CROSSING_STEPS):
        mid = (lo + hi) / 2
        inner = offset(shape, -mid)
        if inner.Faces:
            area = _area(inner)
            area.add(region, op=AREA_INTERSECTION)
            if area.getShape().Faces:
                lo = mid
                continue
        hi = mid
    return lo


def pocket(shape, toolRadius, stepover, mode=POCKET_OFFSET, angle=0.0):
    """pocket(shape, toolRadius, stepover, mode, angle) ... passes clearing the faces of shape;
    zigzag lines run at angle degrees."""
    area = _area(shape)
    return area.makePocket(mode=mode, tool_radius=toolRadius, stepover=stepover, angle=angle)


def atZ(shape, z):
    """atZ(shape, z) ... a copy of a flat shape moved to height z."""
    moved = shape.copy()
    moved.translate(FreeCAD.Vector(0, 0, z - shape.BoundBox.ZMin))
    return moved


def _segmentDistance(p, a, b):
    ab = b - a
    t = max(0.0, min(1.0, (p - a).dot(ab) / ab.dot(ab))) if ab.Length else 0.0
    return (a + ab * t - p).Length


def inscribedRadius(edge, point):
    """inscribedRadius(edge, point) ... the inscribed circle radius at point on a Voronoi edge:
    its distance to the edge's source point or segment."""
    source = edge.Cell.getSource()
    if edge.Cell.containsPoint():
        return (point - source).Length
    return _segmentDistance(point, source[0], source[1])


def _samplePoints(edge, deflection):
    shape = edge.toShape(0)
    if edge.isCurved():
        return shape.discretize(QuasiDeflection=deflection)
    points = [shape.Vertexes[0].Point, shape.Vertexes[-1].Point]
    if edge.Cell.containsPoint() and edge.Twin.Cell.containsPoint():
        # between two points the radius is least where the edge passes closest to them
        a, b = points
        foot = a + (b - a) * ((edge.Cell.getSource() - a).dot(b - a) / (b - a).dot(b - a))
        if 0 < (foot - a).dot(b - a) < (b - a).dot(b - a):
            points.insert(1, foot)
    return points


def _crossing(edge, p0, p1, radius):
    lo, hi = p0, p1
    inside = inscribedRadius(edge, lo) <= radius
    for _ in range(CROSSING_STEPS):
        mid = (lo + hi) * 0.5
        if (inscribedRadius(edge, mid) <= radius) == inside:
            lo = mid
        else:
            hi = mid
    return (lo + hi) * 0.5


def trimmedMedial(wires, radius, depthAt, deflection):
    """trimmedMedial(wires, radius, depthAt, deflection) ... the medial wires cut back to where the
    inscribed radius is at most radius, as lists of line edges at depthAt(radius) below them. Past
    that radius the bit would only run along the flat floor."""
    result = []
    for wire in wires:
        current = []
        for edge in wire:
            points = _samplePoints(edge, deflection)
            radii = [inscribedRadius(edge, p) for p in points]
            for p0, r0, p1, r1 in zip(points, radii, points[1:], radii[1:]):
                if r0 > radius and r1 > radius:
                    if current:
                        result.append(current)
                        current = []
                    continue
                if r0 > radius:
                    p0, r0 = _crossing(edge, p0, p1, radius), radius
                end = r1 > radius
                if end:
                    p1, r1 = _crossing(edge, p0, p1, radius), radius
                a = FreeCAD.Vector(p0.x, p0.y, depthAt(r0))
                b = FreeCAD.Vector(p1.x, p1.y, depthAt(r1))
                if not a.isEqual(b, Path.Geom.Tolerance):
                    current.append(Part.Edge(Part.LineSegment(a, b)))
                if end and current:
                    result.append(current)
                    current = []
        if current:
            result.append(current)
    return result
