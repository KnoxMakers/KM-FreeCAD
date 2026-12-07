# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Geometry for a flat-bottom V-carve: the flat area, the medial axis cut back to where the bit
reaches the flat depth, and the floor pocket. All offsets go through Path.Area; OCC's
makeOffset2D fails once an inset splits a face in two."""

import FreeCAD
import Part
import Path

from PathScripts import PathUtils

# leftovers thinner than this fraction of the tool's diameter are not worth a pass
REST_THINNEST = 0.1

# how far apart Path.Area takes two points to be the same
AREA_ACCURACY = Path.Area.getDefaultParams()["Accuracy"]

# Path.Area enum values (AreaParams.h)
AREA_DIFFERENCE = 1
AREA_INTERSECTION = 2
POCKET_ZIGZAG = 1
POCKET_OFFSET = 2

# bisection steps to place the point where the inscribed radius crosses the flat radius
CROSSING_STEPS = 30


def makeArea(shape):
    area = Path.Area()
    # the shape's own plane: PathUtils.makeWorkplane sits 1e-7 below a face with B-spline edges,
    # and Area then skips the face as not coplanar
    area.setPlane(shape.Faces[0] if shape.Faces else shape.Wires[0])
    area.add(shape)
    return area


def offset(shape, distance):
    """offset(shape, distance) ... the faces of shape grown by distance (negative shrinks)."""
    return makeArea(shape).makeOffset(offset=distance)


def difference(shape, minus):
    """difference(shape, minus) ... the faces of shape with the faces of minus taken out."""
    if minus.isNull() or not minus.Faces:
        return shape
    area = makeArea(shape)
    area.add(minus, op=AREA_DIFFERENCE)
    return area.getShape()


def common(shape, other):
    """common(shape, other) ... the faces of shape inside the faces of other."""
    area = makeArea(shape)
    area.add(other, op=AREA_INTERSECTION)
    return area.getShape()


def rest(shape, clearedAreas, diameter, inner=None, material=None):
    """rest(shape, clearedAreas, diameter, inner, material) ... the faces of shape a tool of
    diameter still has to cut once clearedAreas (Path.Area or shapes) are cut, or None if nothing:
    what is left inside the faces of material if given, only the pieces reaching into the faces of
    inner if given, grown by the tool's diameter so it can get at it, inside shape.
    Path.Area.getRestArea is slow on long paths and crashes on areas not made from a path."""
    z = shape.BoundBox.ZMax
    left = makeArea(shape)
    for cleared in clearedAreas:
        faces = cleared.getShape() if hasattr(cleared, "getShape") else cleared
        if not faces.Faces and faces.Wires:
            # CAM's cleared areas hand back outlines; an outline inside another is a hole
            faces = Part.makeFace(faces.Wires, "Part::FaceMakerBullseye")
        if faces.Faces:
            left.add(atZ(faces, z), op=AREA_DIFFERENCE)
    left = left.getShape()
    # shrinking and growing back misses edges by a hair: drop leftovers that thin
    thin = diameter * REST_THINNEST / 2
    left = offset(left, -thin) if left.Faces else left
    if not left.Faces:
        return None
    left = offset(left, thin)
    if material is not None:
        left = common(left, atZ(material, z))
        if not left.Faces:
            return None
    if inner is not None:
        reaching = common(left, atZ(inner, z)).Faces if inner.Faces else []
        points = [f.Vertexes[0].Point for f in reaching]
        # Area's faces can come back turned over; whole pieces, holes in them, from the outlines
        pieces = Part.makeFace(left.Wires, "Part::FaceMakerBullseye").Faces
        # Area puts the corners of the common back on its own arcs, a hair off
        pieces = [f for f in pieces if any(f.isInside(p, thin, True) for p in points)]
        if not pieces:
            return None
        left = Part.makeCompound(pieces)
    # room for the whole tool beside every bit of it: a pass whose edge reaches a point runs
    # up to a diameter away
    region = common(offset(left, diameter), shape)
    return region if region.Faces else None


def farthestInside(region, shape):
    """farthestInside(region, shape) ... how far the faces of region reach in from the edges of
    shape."""
    lo, hi = 0.0, shape.BoundBox.DiagonalLength
    for _ in range(CROSSING_STEPS):
        mid = (lo + hi) / 2
        inner = offset(shape, -mid)
        if inner.Faces:
            area = makeArea(inner)
            area.add(region, op=AREA_INTERSECTION)
            if area.getShape().Faces:
                lo = mid
                continue
        hi = mid
    return lo


def pocket(shape, toolRadius, stepover, mode=POCKET_OFFSET, angle=0.0):
    """pocket(shape, toolRadius, stepover, mode, angle) ... passes clearing the faces of shape;
    zigzag lines run at angle degrees."""
    area = makeArea(shape)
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


def onOpening(points, opening, face):
    """onOpening(points, opening, face) ... whether points (in XY) are all nearer opening, an open
    edge of face, than its other edges: a cut there would make a wall where there is none."""
    others = [w for w in face.Wires if w.distToShape(opening)[0] > Path.Geom.Tolerance]
    if not others:
        return True
    others = Part.makeCompound(others)
    z = face.BoundBox.ZMax
    for p in points:
        v = Part.Vertex(FreeCAD.Vector(p.x, p.y, z))
        if v.distToShape(opening)[0] >= v.distToShape(others)[0] - Path.Geom.Tolerance:
            return False
    return True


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
