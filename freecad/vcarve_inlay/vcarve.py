# SPDX-License-Identifier: LGPL-2.1-or-later

# ***************************************************************************
# *   Copyright (c) 2020 sliptonic <shopinthewoods@gmail.com>               *
# *                                                                         *
# *   This program is free software; you can redistribute it and/or modify  *
# *   it under the terms of the GNU Lesser General Public License (LGPL)    *
# *   as published by the Free Software Foundation; either version 2 of     *
# *   the License, or (at your option) any later version.                   *
# *   for detail see the LICENCE text file.                                 *
# *                                                                         *
# *   This program is distributed in the hope that it will be useful,       *
# *   but WITHOUT ANY WARRANTY; without even the implied warranty of        *
# *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the         *
# *   GNU Library General Public License for more details.                  *
# *                                                                         *
# *   You should have received a copy of the GNU Library General Public     *
# *   License along with this program; if not, write to the Free Software   *
# *   Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  *
# *   USA                                                                   *
# *                                                                         *
# ***************************************************************************

# Copied from FreeCAD's Path/Op/Vcarve.py (main 62e65b752c8) and loaded in its place as
# Path.Op.Vcarve. Changed: Final Depth can be a flat bottom (FlatBottom), with a clearing operation
# taking the floor out first; faces and their wires are cut in TSP order; a sketch's closed
# outlines are carved; faces, geometry and the top of the material come from methods the plug
# operation overrides.

import FreeCAD
import Path
import math
import tsp_solver

from Path.Op import Base as PathOp
from Path.Op import EngraveBase as PathEngraveBase
from PathScripts import PathUtils

from Path.Op import Util as PathOpUtil

from Path.Op import VcarveClearing as clearing
from freecad.vcarve_inlay import (
    DISCRETIZE,
    FLOOR_STEP_OVER,
    ZIGZAG_ANGLE,
    flat,
    unitDefault,
)

FLOOR_PATTERNS = {"ZigZagOffset": flat.POCKET_ZIGZAG, "Offset": flat.POCKET_OFFSET, "None": None}

from PySide.QtCore import QT_TRANSLATE_NOOP

# lazily loaded modules
from lazy_loader.lazy_loader import LazyLoader

Part = LazyLoader("Part", globals(), "Part")

__doc__ = "Class and implementation of CAM Vcarve operation"

PRIMARY = 0
SECONDARY = 1
EXTERIOR1 = 2
EXTERIOR2 = 3
COLINEAR = 4
TWIN = 5
BORDERLINE = 6

# There is a bug in logging library. To enable debugging - set True also in Gui/Vcarve.py

if False:
    Path.Log.setLevel(Path.Log.Level.DEBUG, Path.Log.thisModule())
    Path.Log.trackModule(Path.Log.thisModule())
else:
    Path.Log.setLevel(Path.Log.Level.INFO, Path.Log.thisModule())


translate = FreeCAD.Qt.translate


def _collectVoronoiWires(vd):
    edges = [e for e in vd.Edges if e.Color == PRIMARY]
    vertex = {}
    for e in edges:
        for v in e.Vertices:
            i = v.Index
            j = vertex.get(i, [])
            j.append(e)
            vertex[i] = j

    # knots are the start and end points of a wire
    knots = [i for i in vertex if len(vertex[i]) == 1]
    knots.extend([i for i in vertex if len(vertex[i]) > 2])
    if len(knots) == 0:
        for i in vertex:
            if len(vertex[i]) > 0:
                knots.append(i)
                break

    def consume(v, edge):
        vertex[v] = [e for e in vertex[v] if e.Index != edge.Index]
        return len(vertex[v]) == 0

    def traverse(vStart, edge, edges):
        if vStart == edge.Vertices[0].Index:
            vEnd = edge.Vertices[1].Index
            edges.append(edge)
        else:
            vEnd = edge.Vertices[0].Index
            edges.append(edge.Twin)

        consume(vStart, edge)
        if consume(vEnd, edge):
            return None
        return vEnd

    wires = []
    while knots:
        we = []
        vFirst = knots[0]
        vStart = vFirst
        vLast = vFirst
        if len(vertex[vStart]):
            while vStart is not None:
                vLast = vStart
                edges = vertex[vStart]
                if len(edges) > 0:
                    edge = edges[0]
                    vStart = traverse(vStart, edge, we)
                else:
                    vStart = None
            wires.append(we)
        if len(vertex[vFirst]) == 0:
            knots = [v for v in knots if v != vFirst]
        if len(vertex[vLast]) == 0:
            knots = [v for v in knots if v != vLast]
    return wires


def _moved(pos, command):
    """Where command leaves the tool, from pos (None before the first move)."""
    p = command.Parameters
    if not any(k in p for k in "XYZ"):
        return pos
    base = FreeCAD.Vector(0, 0, 0) if pos is None else pos
    return FreeCAD.Vector(p.get("X", base.x), p.get("Y", base.y), p.get("Z", base.z))


def _straightened(pathlist, tolerance):
    """pathlist with arcs that keep within tolerance of a straight line made straight: the slivers
    of arcs Area leaves where offsets meet, a hair long, which some readers take for whole
    circles."""
    result, pos = [], None
    for command in pathlist:
        end = _moved(pos, command)
        if command.Name in ("G2", "G3") and pos is not None:
            p = command.Parameters
            cx, cy = pos.x + p.get("I", 0.0), pos.y + p.get("J", 0.0)
            radius = math.hypot(pos.x - cx, pos.y - cy)
            sweep = (math.atan2(end.y - cy, end.x - cx) - math.atan2(pos.y - cy, pos.x - cx)) % (
                2 * math.pi
            )
            if command.Name == "G2":
                sweep = (2 * math.pi - sweep) % (2 * math.pi)
            chord = math.hypot(end.x - pos.x, end.y - pos.y)
            # a chord of nothing is a whole circle
            if chord > Path.Geom.Tolerance and radius * (1 - math.cos(sweep / 2)) < tolerance:
                params = {"X": end.x, "Y": end.y, "Z": end.z}
                if "F" in p:
                    params["F"] = p["F"]
                command = Path.Command("G1", params)
        result.append(command)
        pos = end
    return result


def _onFloor(floor, start, end, tolerance):
    """Whether the straight line from start to end stays on the faces of floor: its middle on
    them, and short of its ends, which may lie on their edges, it meets none."""
    z = floor.BoundBox.ZMax
    a, b = FreeCAD.Vector(start.x, start.y, z), FreeCAD.Vector(end.x, end.y, z)
    length = (b - a).Length
    if length < tolerance:
        return True
    if not any(f.isInside((a + b) / 2, 0.0, True) for f in floor.Faces):
        return False
    if length < 3 * tolerance:
        return True
    trim = (b - a) * (tolerance / length)
    line = Part.Edge(Part.LineSegment(a + trim, b - trim))
    return line.distToShape(Part.makeCompound(floor.Wires))[0] > Path.Geom.Tolerance


def _sortVoronoiWires(wires, start):
    """wires (lists of Voronoi edges) in the order of CAM's TSP solver from start, each one cut
    whichever way round is shorter."""
    if len(wires) < 2:
        return wires
    tunnels = []
    for w in wires:
        begin, end = w[0].Vertices[0].toPoint(), w[-1].Vertices[1].toPoint()
        tunnels.append({"startX": begin.x, "startY": begin.y, "endX": end.x, "endY": end.y})
    order = tsp_solver.solveTunnels(tunnels, allowFlipping=True, routeStartPoint=[start.x, start.y])
    return [
        [e.Twin for e in reversed(wires[t["index"]])] if t["flipped"] else wires[t["index"]]
        for t in order
    ]


def _sortFaces(faces, start):
    """faces in the order of CAM's TSP solver through their centers, from start."""
    if len(faces) < 2:
        return list(faces)
    centers = [(f.BoundBox.Center.x, f.BoundBox.Center.y) for f in faces]
    return [faces[i] for i in tsp_solver.solve(points=centers, startPoint=[start.x, start.y])]


def _lastPosition(pathlist, default):
    """Where the tool is in XY after pathlist, else default."""
    for cmd in reversed(pathlist):
        if "X" in cmd.Parameters and "Y" in cmd.Parameters:
            return FreeCAD.Vector(cmd.Parameters["X"], cmd.Parameters["Y"], 0)
    return default


def getReversedEdge(edge):
    # returns a reversed edge (copy of original edge)
    curve = edge.Curve
    first = edge.FirstParameter
    last = edge.LastParameter
    curve_c = curve.copy()
    curve_c.reverse()
    return Part.Edge(curve_c, curve_c.reversedParameter(last), curve_c.reversedParameter(first))


def generateVirtualBackTrackEdges(positionHistory, nextEdge, tolerance) -> list:
    """
    Generate a list of "virtual edges" to backtrack using normal G1 moves instead lifting
    toolbit and repositioning using G0 to get to beginning of nextEdge.
    Those virtual edges are either already carved or are part of nextEdge anyway so it's safe
    to follow them without lifting toolbit. This approach makes carving a lot of faster.
    """

    if not positionHistory or len(positionHistory) < 2:
        return []

    backTrackEdges = []

    currentPosition = positionHistory[-1]
    previousPosition = positionHistory[-2]

    nextEdgeStart = nextEdge.valueAt(nextEdge.FirstParameter)
    nextEdgeEnd = nextEdge.valueAt(nextEdge.LastParameter)

    # Scenario 1
    #
    # in some cases travelling between wires looks like that:
    # A ========= B ------- D
    #             |
    #             C
    #
    # we follow first wire from A to B - new wire starts at C and goes through B -> D
    # Repositioning to position C using G0 command does not make sense and it's slow
    # We can insert "virtual" edge B->C at the beginning of a second wire to make
    # continuous CNC head movement
    #

    if nextEdgeEnd.isEqual(currentPosition, tolerance):
        # virtual edge is "reversed"
        virtualEdge = Part.Edge(Part.LineSegment(nextEdgeEnd, nextEdgeStart))
        backTrackEdges.append(virtualEdge)

    # Scenario 2
    # next edge has common node with previous position but it's reversed
    #  A     C
    #   \   //
    #    \ //
    #     B
    # We went from B to C and next wire edge starts at A and goes back to B
    # Normally we would G0 jump from C to A and start from there,
    # but we can go back from C to B and then to A (by adding extra edge which
    # is reversed A->B edge).

    elif nextEdgeEnd.isEqual(previousPosition, tolerance):
        # travel back to the previous toolbit position
        virtualEdge = Part.Edge(Part.LineSegment(currentPosition, previousPosition))
        backTrackEdges.append(virtualEdge)
        # instead of G0 - just carve the edge in reverse direction
        backTrackEdges.append(getReversedEdge(nextEdge))

    return backTrackEdges


def canSkipRepositioning(positionHistory, newPosition, tolerance):
    """
    Calculate if it makes sense to raise head to safe height and reposition before
    starting to cut another edge
    """

    if not positionHistory:
        return False

    currentPosition = positionHistory[-1]
    previousPosition = positionHistory[-2]

    # get vertex position on X/Y plane only
    v0 = FreeCAD.Base.Vector(currentPosition.x, currentPosition.y)
    v1 = FreeCAD.Base.Vector(newPosition.x, newPosition.y)

    # do not bother with G0 if new and current position differ by less than 0.5 mm in X/Y
    if v0.distanceToPoint(v1) <= 0.5:
        return True

    # if new position is same as previous head position we can essentially
    # go back traversing same edge. This is handy with short "detour" edges like that:
    #
    #      A--------------B===============C
    #                     |
    #                     D
    # We are travelling wire from A -> B -> D within first wire and ending at D. New wire starts with edge going from
    # B to C. We don't need to G0 to point B, we can skip positioning because if we travel G1 move from D to B we will follow already
    # carved path

    if newPosition.isEqual(previousPosition, tolerance):
        return True

    return False


class _Geometry(object):
    """POD class so the limits only have to be calculated once."""

    def __init__(self, zStart, zStop, zScale, zStepDown):
        self.start = zStart
        self.stop = zStop
        self.scale = zScale
        self.stepDown = zStepDown
        self.stepDownPass = 1

        # offset is used in finishing passes to override
        # any calculated vcarving depths. Usually going deeper 0.1-0.2 mm on finishing pass can help
        # remove "fuzzy skin" or other imperfections.
        self.offset = 0

    def incrementStepDownDepth(self, maximumUsableDepth):
        """
        Increase stepDown depth before starting new carving pass.
        :returns: True if successful, False if maximum depth achieved
        """

        # do not allow one to increase depth if we are already at stop depth
        if self.maximumDepth == self.stop:
            return False

        # do not allow one to increase depth if we are already at
        # maximum usable depth

        if self.maximumDepth <= maximumUsableDepth:
            return False

        self.stepDownPass += 1
        return True

    @property
    def maximumDepth(self):
        """
        Return maximum vcarving depth computed from step down setting and pass number
        """

        if self.stepDown == 0:
            return self.stop

        return max(self.stop, self.start - (self.stepDownPass * self.stepDown))

    @classmethod
    def FromTool(cls, tool, zStart, zFinal, zStepDown=0):
        rMax = float(tool.Diameter) / 2.0
        rMin = float(tool.TipDiameter) / 2.0
        toolangle = math.tan(math.radians(tool.CuttingEdgeAngle.Value / 2.0))
        zScale = 1.0 / toolangle
        zStop = zStart - rMax * zScale
        zOff = rMin * zScale

        return _Geometry(zStart + zOff, max(zStop + zOff, zFinal), zScale, zStepDown)

    @classmethod
    def FromObj(cls, obj, model, faces=None):
        if faces:
            zStart = max(f.BoundBox.ZMax for f in faces)
        elif obj.BaseShapes and hasattr(obj.BaseShapes[0], "Shape"):
            zStart = obj.BaseShapes[0].Shape.BoundBox.ZMax
        elif obj.Base and obj.Base[0][0] and hasattr(obj.Base[0][0], "Shape"):
            if len(obj.Base[0]) > 1 and "Face" in obj.Base[0][1][0]:
                faceName = obj.Base[0][1][0]
                faceIndex = int(faceName.replace("Face", "")) - 1
                face = obj.Base[0][0].Shape.Faces[faceIndex]
                zStart = face.BoundBox.ZMax
            else:
                zStart = obj.Base[0][0].Shape.BoundBox.ZMax
        else:
            zStart = model.Shape.BoundBox.ZMax
            Path.Log.error("Base object not set")
        finalDepth = obj.FinalDepth.Value
        stepDown = abs(obj.StepDown.Value)

        return cls.FromTool(obj.ToolController.Tool, zStart, finalDepth, stepDown)


def _document(obj):
    """The document obj is in; for the Setup Sheet's prototype of an operation, which has none, the
    active document, whose Job is being edited."""
    return getattr(obj, "Document", None) or FreeCAD.ActiveDocument


def _flatProperties(obj):
    """(type, name, group, tooltip, default) of the Flat Bottom and Clearing properties."""
    tip = lambda text: QT_TRANSLATE_NOOP("App::Property", text)  # noqa: E731
    floor, clear = "Flat Bottom", "Clearing"
    return [
        (
            "App::PropertyBool",
            "FlatBottom",
            floor,
            tip(
                "Cut wide areas flat at Final Depth: the V-bit cuts the walls down to it and "
                "clears what the Clearing tools and earlier operations left of the floor"
            ),
            False,
        ),
        (
            "App::PropertyEnumeration",
            "FloorPattern",
            floor,
            tip("How the V-bit clears what is left of the floor; None leaves it"),
            list(FLOOR_PATTERNS),
        ),
        (
            "App::PropertyAngle",
            "FloorAngle",
            floor,
            tip("Direction of the V-bit's zigzag lines"),
            ZIGZAG_ANGLE,
        ),
        (
            "App::PropertyDistance",
            "FloorStepOver",
            floor,
            tip("Distance between the V-bit's floor passes"),
            unitDefault(FLOOR_STEP_OVER, _document(obj)),
        ),
        (
            "App::PropertyDistance",
            "FloorLeftover",
            floor,
            tip("Highest ridge or patch the V-bit leaves above the floor"),
            0.0,
        ),
        (
            "App::PropertyLinkList",
            "ClearingTools",
            clear,
            tip(
                "End mills that clear the flat floor first, largest first, each in its own "
                "operation before this one and each only where the ones before it could not reach"
            ),
            [],
        ),
    ]


def _diameter(tc):
    return float(tc.Tool.Diameter) if tc is not None else 0.0


def _faces(shape):
    """The faces of shape; for a sketch, which has only wires, faces made from its closed wires
    (a wire inside another is a hole)."""
    if shape.Faces:
        return shape.Faces
    closed = [w for w in shape.Wires if w.isClosed()]
    return Part.makeFace(closed, "Part::FaceMakerBullseye").Faces if closed else []


def _calculate_depth(MIC, geom):
    # given a maximum inscribed circle (MIC) and tool angle,
    # return depth of cut relative to zStart.
    depth = geom.start - round(MIC * geom.scale, 4)

    return max(depth, geom.maximumDepth) + geom.offset


def _get_maximumUsableDepth(wires, geom):
    """
    Calculate maximum engraving depth for a list of wires
    belonging to one face.
    """

    def _get_depth(MIC, geom):
        """Similar logic to _calculate_depth but without stepdown and offset calculations"""
        depth = geom.start - round(MIC * geom.scale, 4)
        return max(depth, geom.stop)

    min_depth = None

    for wire in wires:
        for edge in wire:
            dist = edge.getDistances()
            depth = min(_get_depth(dist[0], geom), _get_depth(dist[1], geom))

            if min_depth is None:
                min_depth = depth
            else:
                min_depth = min(min_depth, depth)

    return min_depth


def _getPartEdge(edge, geom):
    dist = edge.getDistances()
    zBegin = _calculate_depth(dist[0], geom)
    zEnd = _calculate_depth(dist[1], geom)
    return edge.toShape(zBegin, zEnd)


def _getPartEdges(obj, vWire, geom):
    edges = []
    for e in vWire:
        edges.append(_getPartEdge(e, geom))
    return edges


class ObjectVcarve(PathEngraveBase.ObjectOp):
    """Proxy class for Vcarve operation."""

    def __init__(self, obj, name, parentJob):
        super().__init__(obj, name, parentJob)
        self.wires = []

    def opFeatures(self, obj):
        """opFeatures(obj) ... return all standard features and edges based geometries"""
        return (
            PathOp.FeatureTool
            | PathOp.FeatureHeights
            | PathOp.FeatureDepths
            | PathOp.FeatureStepDown
            | PathOp.FeatureBaseFaces
            | PathOp.FeatureCoolant
        )

    def setupAdditionalProperties(self, obj):
        if not hasattr(obj, "BaseShapes"):
            obj.addProperty(
                "App::PropertyLinkList",
                "BaseShapes",
                "Path",
                QT_TRANSLATE_NOOP("App::Property", "Additional base objects to be engraved"),
            )
        obj.setEditorMode("BaseShapes", 2)  # hide

        if not hasattr(obj, "OptimizeMovements"):

            obj.addProperty(
                "App::PropertyBool",
                "OptimizeMovements",
                "Path",
                QT_TRANSLATE_NOOP("App::Property", "Optimize movements"),
            )
            obj.OptimizeMovements = False

        if not hasattr(obj, "FinishingPass"):
            obj.addProperty(
                "App::PropertyBool",
                "FinishingPass",
                "Path",
                QT_TRANSLATE_NOOP("App::Property", "Add finishing pass"),
            )
            obj.FinishingPass = False

        if not hasattr(obj, "FinishingPassZOffset"):
            obj.addProperty(
                "App::PropertyDistance",
                "FinishingPassZOffset",
                "Path",
                QT_TRANSLATE_NOOP("App::Property", "Finishing pass Z offset"),
            )

            obj.FinishingPassZOffset = "0.00"

        for kind, name, group, tip, default in _flatProperties(obj):
            if not hasattr(obj, name):
                obj.addProperty(kind, name, group, tip)
                setattr(obj, name, default)
        obj.setEditorMode("FloorLeftover", 1)  # read-only: what the floor passes leave

    def addDiscretize(self, obj):
        obj.addProperty(
            "App::PropertyDistance",
            "Discretize",
            "Path",
            QT_TRANSLATE_NOOP("App::Property", "The deflection value for discretizing arcs"),
        )

    def initOperation(self, obj):
        """initOperation(obj) ... create vcarve specific properties."""
        self.addDiscretize(obj)
        obj.addProperty(
            "App::PropertyFloat",
            "Colinear",
            "Path",
            QT_TRANSLATE_NOOP(
                "App::Property",
                "Cutoff for removing colinear segments (degrees). \
                        default=10.0.",
            ),
        )
        obj.addProperty(
            "App::PropertyFloat",
            "Tolerance",
            "Path",
            QT_TRANSLATE_NOOP("App::Property", "Vcarve Tolerance"),
        )

        obj.Colinear = 10.0
        obj.Discretize = unitDefault(DISCRETIZE, _document(obj))
        obj.Tolerance = Path.Preferences.defaultGeometryTolerance()
        # keep copy in local object to use in methods which do not operate directly on obj
        # we use getattr because OpsDefaultEditor may trigger this method to gather list of
        # default operation settings but reading from OpPrototype object fails
        self.Tolerance = getattr(obj, "Tolerance", Path.Preferences.defaultGeometryTolerance())
        self.setupAdditionalProperties(obj)

    def opOnDocumentRestored(self, obj):
        self.setupAdditionalProperties(obj)
        if obj.getTypeIdOfProperty("Discretize") == "App::PropertyFloat":
            # FreeCAD's V-carve keeps it as a plain number of mm
            mm = obj.Discretize
            obj.removeProperty("Discretize")
            self.addDiscretize(obj)
            obj.Discretize = mm

    def buildMedialWires(self, obj, faces):
        """
        constructs a medial axis path using openvoronoi
        :returns: dictionary - each face object is a key containing list of wires"""

        medial_wires_by_face = dict()
        edges_by_face = dict()  # non processed voronoi edges, for debugging

        self.voronoiDebugMedialCache = dict()
        self.voronoiDebugEdgeCache = dict()

        def is_exterior(vertex, face):
            vector = FreeCAD.Vector(vertex.toPoint(face.BoundBox.ZMin))
            u, v = face.Surface.parameter(vector)
            # isPartOfDomain is faster than face.IsInside(...)
            return not face.isPartOfDomain(u, v)

        def insert_many_wires(vd, wires):
            for wire in wires:
                Path.Log.debug("discretize value: {}".format(obj.Discretize))
                pts = wire.discretize(QuasiDeflection=obj.Discretize.Value)
                ptv = [FreeCAD.Vector(p.x, p.y) for p in pts]
                # Check over the last point before just closing the polygon
                # by adding the start again.  If the discretizer was aiming
                # for the last point and missed by a little bit, closing the
                # polygon as is could result in OpenVoronoi truncating the
                # coordinates to a self-intersecting polygon which is invalid.
                # Instead, if the last point is close to the first, remove it
                # and let the final append close the polygon.
                # See issue 8064
                if len(ptv) > 0:
                    dist = ptv[-1].distanceToPoint(ptv[0])
                    if dist < FreeCAD.Base.Precision.confusion():
                        Path.Log.debug(
                            "Removing bad carve point: {} from polygon origin".format(dist)
                        )
                        del ptv[-1]
                ptv.append(ptv[0])

                for i in range(len(ptv) - 1):
                    vd.addSegment(ptv[i], ptv[i + 1])

        for f in faces:
            voronoiWires = []
            vd = Path.Voronoi.Diagram()
            insert_many_wires(vd, f.Wires)

            vd.construct()
            edges_by_face[f] = vd.Edges

            for e in vd.Edges:
                if e.isPrimary():
                    if e.isBorderline():
                        e.Color = BORDERLINE
                    else:
                        e.Color = PRIMARY
                else:
                    e.Color = SECONDARY

            # filter our colinear edged so there are fewer ones
            # to iterate over in colorExterior which is slow
            vd.colorColinear(COLINEAR, obj.Colinear)

            vd.colorExterior(EXTERIOR1)
            vd.colorExterior(EXTERIOR2, lambda v: is_exterior(v, f))

            # if colorTwin is done before colorExterior we seem to have
            # much more weird exterior edges needed to be filtered out,
            # keep it here to be safe
            vd.colorTwins(TWIN)

            voronoiWires.extend(_collectVoronoiWires(vd))

            medial_wires_by_face[f] = voronoiWires

        self.voronoiDebugMedialCache = medial_wires_by_face
        self.voronoiDebugEdgeCache = edges_by_face

        return medial_wires_by_face

    def buildCommandList(self, obj, faces):
        """
        Build command list to cut wires - based on voronoi
        wire list from buildMedialWires.
        :returns: list of Path.Command objects
        """

        def getPositionHistory(wire):
            """
            Get CNC current and previous head position assuming it reached the end of the wire
            returns: previousPosition, currentPostion tuple
            """

            if not wire:
                return None

            lastEdge = wire[-1]
            return (
                lastEdge.valueAt(lastEdge.FirstParameter),
                lastEdge.valueAt(lastEdge.LastParameter),
            )

        def cutWires(wires, pathlist, optimizeMovements=False):
            cutPartWires([_getPartEdges(obj, w, geom) for w in wires], pathlist, optimizeMovements)

        def cutPartWires(partWires, pathlist, optimizeMovements=False):

            positionHistory = None

            for pWire in partWires:
                if pWire:
                    first = not any("X" in c.Parameters for c in pathlist)
                    pathlist.extend(_cutWire(pWire, positionHistory, first))

                    # movement optimization only works if we provide head position history
                    if optimizeMovements:
                        positionHistory = getPositionHistory(pWire)

        def _cutWire(wire, positionHistory=None, first=False):
            path = []

            backtrack_edges = []

            # we start vcarving another wire which may not be connected to previous one
            # but using some routing logic we may avoid raising CNC toolbit and using G0
            # and instead traverse back already carved edges at full speed

            backtrack_edges = generateVirtualBackTrackEdges(positionHistory, wire[0], obj.Tolerance)

            edge_list = backtrack_edges + wire

            e = edge_list[0]
            pos = e.valueAt(e.FirstParameter)

            hSpeed = obj.ToolController.HorizFeed.Value
            vSpeed = obj.ToolController.VertFeed.Value

            # check if we can smart-skip using G0 repositioning which is slow
            if not canSkipRepositioning(positionHistory, pos, obj.Tolerance):
                safe = obj.SafeHeight.Value
                if first:  # come in at Clearance Height
                    path.append(Path.Command("G0", {"Z": obj.ClearanceHeight.Value}))
                    path.append(Path.Command("G0", {"X": pos.x, "Y": pos.y}))
                    path.append(Path.Command("G0", {"Z": safe}))
                else:
                    path.append(Path.Command("G0", {"Z": safe}))
                    path.append(Path.Command("G0", {"X": pos.x, "Y": pos.y, "Z": safe}))
                path.append(Path.Command("G1", {"X": pos.x, "Y": pos.y, "Z": pos.z, "F": vSpeed}))
            else:  # skip repositioning
                # technically hSpeed + vSpeed should be properly recalculated into F parameter
                # as cmdsForEdge does but we either cut max 0.5 mm through stock or backtrack
                # over already carved edges, so hSpeed will be just fine
                path.append(Path.Command("G1", {"X": pos.x, "Y": pos.y, "Z": pos.z, "F": hSpeed}))

            for e in edge_list:
                path.extend(Path.Geom.cmdsForEdge(e, hSpeed=hSpeed, vSpeed=vSpeed))

            return path

        pathlist = []
        pathlist.append(Path.Command("(starting)"))

        geom = self.geometry(obj, faces)
        self.leftover = 0.0
        self._passes = None  # the floor may have changed
        self._clearedAt = {}
        self._carveBox = Part.makeCompound(faces).BoundBox

        # each face separately, faces and the wires in each in TSP order, starting at the lower
        # left corner of the design wherever the origin is
        medialWires = self.buildMedialWires(obj, faces)
        start = FreeCAD.Vector(
            min(f.BoundBox.XMin for f in faces), min(f.BoundBox.YMin for f in faces)
        )
        for face in _sortFaces(list(medialWires), start):
            wires = _sortVoronoiWires(medialWires[face], _lastPosition(pathlist, start))

            # If using depth step-down, calculate maximum usable depth for current face.
            # This is done to avoid adding additional step-down engraving passes when it
            # would make no sense as depth is limited by Maximum Inscribed Circle anyway.

            geom.stepDownPass = 1  # reset pass number
            geom.offset = 0
            maximumUsableDepth = geom.stop

            if geom.stepDown > 0:
                _maximumUsableDepth = _get_maximumUsableDepth(wires, geom)
                if _maximumUsableDepth is not None:
                    maximumUsableDepth = _maximumUsableDepth
                    Path.Log.debug(f"Maximum usable depth for current face: {maximumUsableDepth}")

            cutLevel = cutWires
            if obj.FlatBottom:
                cutLevel = self._flatLevelCutter(obj, face, geom, cutPartWires)

            # first pass
            cutLevel(wires, pathlist, obj.OptimizeMovements)

            # subsequent stepDown depth passes (if any)
            while geom.incrementStepDownDepth(maximumUsableDepth):
                cutLevel(wires, pathlist, obj.OptimizeMovements)

            # add finishing pass if enabled

            if obj.FinishingPass:
                geom.offset = obj.FinishingPassZOffset.Value

                cutLevel(wires, pathlist, obj.OptimizeMovements, finishing=True)

        if obj.FlatBottom and self.clearedAreas(obj, geom.stop):
            pathlist = self._stayOnFloor(obj, pathlist, geom.stop)
        pathlist = _straightened(pathlist, obj.Tolerance)
        if obj.FlatBottom and not Path.Geom.isRoughly(obj.FloorLeftover.Value, self.leftover):
            obj.FloorLeftover = self.leftover
        return pathlist

    def _stayOnFloor(self, obj, pathlist, floorZ):
        """pathlist, feeding straight across the cleared floor from one cut to the next at the
        same depth instead of up to Safe Height and back down, where the line stays on the floor."""
        floor = self.flatRegions(obj)[0]
        tolerance = obj.Tolerance
        result, pos, i = [], None, 0
        while i < len(pathlist):
            j, to = i, pos
            while j < len(pathlist) and pathlist[j].Name == "G0":
                to = _moved(to, pathlist[j])
                j += 1
            if j == i or pos is None or j == len(pathlist) or pathlist[j].Name != "G1":
                pos = _moved(pos, pathlist[i])
                result.append(pathlist[i])
                i += 1
                continue
            plunge = pathlist[j]
            end = _moved(to, plunge)
            level = abs(end.z - pos.z) < tolerance and end.z > floorZ - tolerance
            if level and _onFloor(floor, pos, end, tolerance):
                params = {
                    "X": end.x,
                    "Y": end.y,
                    "Z": end.z,
                    "F": obj.ToolController.HorizFeed.Value,
                }
                result.append(Path.Command("G1", params))
            else:
                result.extend(pathlist[i : j + 1])
            pos, i = end, j + 1
        return result

    def opExecute(self, obj):
        """opExecute(obj) ... process engraving operation"""
        Path.Log.track()

        self.voronoiDebugMedialCache = None
        self.voronoiDebugEdgesCache = None

        if obj.ToolController is None:
            return

        if not hasattr(obj.ToolController.Tool, "CuttingEdgeAngle"):
            Path.Log.info(
                translate(
                    "CAM_Vcarve",
                    "VCarve requires an engraving cutter with a cutting edge angle",
                )
            )
            return

        if obj.ToolController.Tool.CuttingEdgeAngle >= 180.0:
            Path.Log.info(
                translate("CAM_Vcarve", "Engraver cutting edge angle must be < 180 degrees.")
            )
            return

        try:
            faces = self.collectFaces(obj)

            if faces:
                self.commandlist.extend(self.buildCommandList(obj, faces))
            else:
                Path.Log.error(
                    translate(
                        "PathVcarve",
                        "The Job Base Object has no engraveable element. Engraving operation will produce no output.",
                    )
                )

        except Exception:
            Path.Log.warning(
                "Error processing Base object. Engraving operation will produce no output."
            )
            import traceback

            Path.Log.error(f"Engraving operation exception: {traceback.format_exc()}")

    def collectFaces(self, obj):
        """collectFaces(obj) ... the faces to carve: BaseShapes, picked faces, or the Job's 2D
        models."""
        faces = []
        matrix = getattr(self, "_geom_transform_matrix", None)

        for base in obj.BaseShapes:
            if matrix is not None:
                transformed = base.Shape.copy().transformShape(matrix, True, False)
                faces.extend(_faces(transformed))
            else:
                faces.extend(_faces(base.Shape))

        for base, subs in self.baseShapes(obj):
            for sub in subs:
                shape = base.Shape.getElement(sub)
                if isinstance(shape, Part.Face):
                    faces.append(shape)

        if not faces:
            for model in self.model or PathUtils.findParentJob(obj).Model.Group:
                if model.isDerivedFrom("Sketcher::SketchObject") or model.isDerivedFrom(
                    "Part::Part2DObject"
                ):
                    faces.extend(_faces(model.Shape))
        return faces

    def geometry(self, obj, faces):
        """geometry(obj, faces) ... the depth limits of the carve, from the top of faces."""
        return _Geometry.FromObj(obj, None, faces)

    def materialTop(self, obj, faces):
        """materialTop(obj, faces) ... the top of the material the carve starts in."""
        return max(f.BoundBox.ZMax for f in faces)

    def floorRadius(self, obj):
        """floorRadius(obj) ... the radius the V-bit's floor passes cut with: its tip, at least a
        quarter of the floor step over."""
        tipRadius = float(obj.ToolController.Tool.TipDiameter) / 2.0
        return max(tipRadius, obj.FloorStepOver.Value / 4.0)

    def material(self, obj, z):
        """material(obj, z) ... where there is material to cut at z, when the carve reaches past
        it, or None."""
        return None

    def openBoundary(self, obj):
        """openBoundary(obj) ... an edge of the carve that is open, the V-bit cutting no wall
        along it, or None."""
        return None

    def flatRegions(self, obj):
        """flatRegions(obj) ... (flat floor faces, material top, floor Z) of a flat-bottom carve,
        for its clearing operation."""
        faces = self.collectFaces(obj)
        if not faces:
            return None, None, None
        geom = self.geometry(obj, faces)
        radius = (geom.start - geom.stop) / geom.scale
        floors = [flat.offset(f, -radius) for f in faces]
        floor = Part.makeCompound([f for s in floors for f in s.Faces])
        return floor, self.materialTop(obj, faces), geom.stop

    def clearingOps(self, obj):
        """clearingOps(obj) ... the clearing operations made for this carve's Clearing tools,
        largest tool first."""
        # InList names an operation once for each link to obj, its height expressions too
        ops = {
            op.Name: op
            for op in obj.InList
            if getattr(getattr(op, "Proxy", None), "isVcarveClearing", False) and op.VCarve == obj
        }
        return sorted(ops.values(), key=lambda op: -_diameter(op.ToolController))

    def clearingPasses(self, obj):
        """clearingPasses(obj) ... clearing.clearingPasses(obj), worked out once for each run of
        this carve: its clearing operations, which run after it, use the same."""
        key = [
            (op.Name, op.Active, _diameter(op.ToolController))
            + tuple(str(getattr(op, name)) for name in clearing.SETTINGS)
            for op in self.clearingOps(obj)
        ]
        cached = getattr(self, "_passes", None)
        if cached is None or cached[0] != key:
            self._passes = (key, clearing.clearingPasses(obj))
        return self._passes[1]

    def onChanged(self, obj, prop):
        super().onChanged(obj, prop)
        if prop in ("ClearingTools", "FlatBottom", "Active", "Label"):
            # never while the document loads: adding or removing objects then crashes FreeCAD
            restoring = "Restore" in obj.State or obj.Document.Restoring
            if not restoring and hasattr(obj, "ClearingTools"):
                self.syncClearing(obj)

    def syncClearing(self, obj):
        """syncClearing(obj) ... make, order and remove the clearing operations to match the
        Clearing tools: one for each, largest first, just before this carve in its Job."""
        if getattr(self, "_syncing", False):  # what it changes calls it again
            return
        self._syncing = True
        try:
            self._syncClearing(obj)
        finally:
            self._syncing = False

    def _syncClearing(self, obj):
        ops = self.clearingOps(obj)
        if any(getattr(op.Proxy, "deleting", False) for op in ops):
            return
        job = PathUtils.findParentJob(obj)
        tools = {}  # by name: a document object's Python wrapper is not the same each time
        if obj.FlatBottom and job is not None:
            tools = {tc.Name: tc for tc in obj.ClearingTools}
        byTool = {}
        for op in ops:
            name = getattr(op.ToolController, "Name", None)
            if name in tools and name not in byTool:
                byTool[name] = op
            else:
                obj.Document.removeObject(op.Name)
        if not tools:
            return
        ops = [byTool.get(name) or clearing.Create(obj, tc) for name, tc in tools.items()]
        ops.sort(key=lambda op: -_diameter(op.ToolController))
        for number, op in enumerate(ops, 1):
            if op.Active != obj.Active:
                op.Active = obj.Active
            label = translate("VCarveInlay", "%s clearing") % obj.Label
            if len(ops) > 1:
                label = f"{label} {number}"
            if op.Label != label:
                op.Label = label
        group = [op for op in job.Operations.Group if op not in ops]
        index = group.index(obj)
        group[index:index] = ops
        if job.Operations.Group != group:
            job.Operations.Group = group

    def clearedAreas(self, obj, z):
        """clearedAreas(obj, z) ... what the clearing operations and the operations before them
        in the Job clear down to z over the carve, as Path.Area; once a run for each depth, all
        faces at once."""
        key = round(z, 6)
        if key not in self._clearedAt:
            box = self._carveBox
            bbox = FreeCAD.BoundBox(box.XMin, box.YMin, z, box.XMax, box.YMax, z)
            # their passes as they will be, not their paths from the last recompute
            areas = [p[4] for p in self.clearingPasses(obj) if p[4] is not None]
            ops = self.clearingOps(obj)
            before = ops[0] if ops else obj
            # a proxy restored from a file has no job until it runs
            before.Proxy.job = getattr(before.Proxy, "job", None) or self.job
            areas.extend(PathOpUtil.getClearedAreas(before, bbox))
            self._clearedAt[key] = areas
        return self._clearedAt[key]

    def _flatLevelCutter(self, obj, face, geom, cutPartWires):
        """Cut one depth level flat: what is left of the floor once the clearing and earlier
        operations are counted, the wall line where the bit's tip meets the floor, and the medial
        axis out to that line."""
        tipRadius = float(obj.ToolController.Tool.TipDiameter) / 2.0
        step = obj.FloorStepOver.Value
        mode = FLOOR_PATTERNS[obj.FloorPattern]
        floorRadius = self.floorRadius(obj)
        opening = self.openBoundary(obj)

        def cutLevel(wires, pathlist, optimizeMovements=False, finishing=False):
            depth = geom.maximumDepth
            radius = (geom.start - depth) / geom.scale
            inset = flat.offset(face, -radius)
            shapes = []
            if inset.Faces:
                z = depth + geom.offset
                areas = self.clearedAreas(obj, depth)
                # the pass along the walls leaves no more of a leftover that close to them than
                # the floor passes leave between them: not worth a trip down
                width = self._ridgeWidth(obj, tipRadius)
                inner = flat.offset(inset, -width) if width else None
                material = self.material(obj, face.BoundBox.ZMax)
                region = (
                    flat.rest(inset, areas, 2 * floorRadius, inner, material) if areas else inset
                )
                if region is not None and material is not None:
                    region = flat.common(region, material)
                if not finishing and region is not None and region.Faces:
                    if depth == geom.stop:
                        self.leftover = max(
                            self.leftover, self._leftover(obj, inset, region, geom, tipRadius)
                        )
                    if mode is not None and step > 0:
                        passes = flat.pocket(region, floorRadius, step, mode, obj.FloorAngle.Value)
                        if passes.Wires:
                            keepDown = 2 * step if mode == flat.POCKET_OFFSET else 0
                            shapes.append((flat.atZ(passes, z), keepDown))
                        if areas:
                            # the edges of what was left, slivers too thin for the passes
                            shapes.append((flat.atZ(Part.makeCompound(region.Wires), z), 0))
                walls = inset.Wires
                if opening is not None:
                    walls = [w for w in walls if not flat.onOpening(w.discretize(8), opening, face)]
                if walls:
                    shapes.append((flat.atZ(Part.makeCompound(walls), z), 0))
            for shape, keepDown in shapes:
                pathlist.extend(self._shapeCommands(obj, shape, pathlist, keepDown))
            depthAt = lambda r: _calculate_depth(r, geom)
            partWires = flat.trimmedMedial(wires, radius, depthAt, obj.Discretize.Value)
            if opening is not None:
                middle = lambda e: e.valueAt((e.FirstParameter + e.LastParameter) / 2)
                partWires = [
                    w for w in partWires if not flat.onOpening(map(middle, w), opening, face)
                ]
            cutPartWires(partWires, pathlist, optimizeMovements)

        return cutLevel

    def _leftover(self, obj, inset, region, geom, tipRadius):
        """Highest the V-bit leaves the floor of region: ridges between its passes, or, with no
        floor passes, the uncut patch, which rises from the wall line at the bit's angle."""
        depth = geom.start - geom.stop - tipRadius * geom.scale
        width = self._ridgeWidth(obj, tipRadius)
        if width is not None:
            return width * geom.scale
        return min(depth, flat.farthestInside(region, inset) * geom.scale)

    def _ridgeWidth(self, obj, tipRadius):
        """How far the V-bit's floor passes leave a ridge from the nearest pass, or None with no
        floor passes."""
        step = obj.FloorStepOver.Value
        if obj.FloorPattern == "ZigZagOffset":
            return max(0.0, step / 2 - tipRadius)
        if obj.FloorPattern == "Offset":
            # the rings close up unevenly in the middle: up to a whole step apart
            return max(0.0, step - tipRadius)
        return None

    def _shapeCommands(self, obj, shape, pathlist, keepDown=0):
        """G-code for the closed wires of shape, retracting to Safe Height between wires further
        apart than keepDown."""
        params = {
            "threshold": keepDown,
            "shapes": [shape],
            "feedrate": obj.ToolController.HorizFeed.Value,
            "feedrate_v": obj.ToolController.VertFeed.Value,
            "resume_height": obj.SafeHeight.Value,
            "retraction": obj.SafeHeight.Value,
            "return_end": True,
            "preamble": False,
            "sort_mode": 1,
            "verbose": True,
        }
        x = next((c.Parameters["X"] for c in reversed(pathlist) if "X" in c.Parameters), None)
        y = next((c.Parameters["Y"] for c in reversed(pathlist) if "Y" in c.Parameters), None)
        if x is not None and y is not None:
            params["start"] = FreeCAD.Vector(x, y, obj.SafeHeight.Value)
        commands = Path.fromShapes(**params)[0].Commands
        if commands and commands[0].Name == "G0" and list(commands[0].Parameters) == ["Z"]:
            commands = commands[1:]
        safe = Path.Command("G0", {"Z": obj.SafeHeight.Value})
        if x is None and commands:  # first: over to it at Clearance Height, then down
            clearance = Path.Command("G0", {"Z": obj.ClearanceHeight.Value})
            return [clearance, commands[0], safe] + commands[1:]
        # the tool may still be down in the cut from the medial axis before
        return [safe] + commands

    def opUpdateDepths(self, obj):
        """updateDepths(obj) ... engraving is always done at the top most z-value"""
        job = PathUtils.findParentJob(obj)
        self.opSetDefaultValues(obj, job)

    def opSetDefaultValues(self, obj, job):
        """opSetDefaultValues(obj) ... set depths for vcarving"""
        if PathOp.FeatureDepths & self.opFeatures(obj):
            if job and len(job.Model.Group) > 0:
                bb = job.Proxy.modelBoundBox(job)
                obj.OpStartDepth = bb.ZMax
                obj.OpFinalDepth = job.Stock.Shape.BoundBox.ZMin
            else:
                obj.OpFinalDepth = -0.1

    def isToolSupported(self, obj, tool):
        """isToolSupported(obj, tool) ... returns True if v-carve op can work with tool."""
        return (
            hasattr(tool, "Diameter")
            and hasattr(tool, "CuttingEdgeAngle")
            and hasattr(tool, "TipDiameter")
        )

    def debugVoronoiMedial(self, obj):
        """Debug function to display calculated voronoi medial wires"""

        if not getattr(self, "voronoiDebugMedialCache", None):
            Path.Log.error("debugVoronoi: empty debug cache. Recompute VCarve operation first")
            return

        vPart = FreeCAD.activeDocument().addObject("App::Part", f"{obj.Name}-VoronoiDebugMedial")

        wiresToShow = []

        for face, wires in self.voronoiDebugMedialCache.items():
            for wire in wires:
                currentPartWire = Part.Wire()
                currentPartWire.fixTolerance(0.01)
                for edge in wire:
                    currentEdge = edge.toShape()

                    for v in currentEdge.Vertexes:
                        v.fixTolerance(0.1)

                    currentPartWire.add(currentEdge)
                wiresToShow.append(currentPartWire)

        for w in wiresToShow:
            vPart.addObject(Part.show(w))

    def debugVoronoiEdges(self, obj):
        """Debug function to display calculated voronoi edges"""

        if not getattr(self, "voronoiDebugEdgeCache", None):
            Path.Log.error("debugVoronoi: empty debug cache. Recompute VCarve operation first")
            return

        vPart = FreeCAD.activeDocument().addObject("App::Part", f"{obj.Name}-VoronoiDebugEdge")

        edgesToShow = []

        for face, edges in self.voronoiDebugEdgeCache.items():
            for edge in edges:  # those are voronoi Edge objects, not FC Edge
                currentEdge = edge.toShape()

                edgesToShow.append(currentEdge)

        for e in edgesToShow:
            vPart.addObject(Part.show(e))


def SetupProperties():
    return ["Discretize"]


def Create(name, obj=None, parentJob=None):
    """Create(name) ... Creates and returns a Vcarve operation."""
    if obj is None:
        obj = FreeCAD.ActiveDocument.addObject("Path::FeaturePython", name)
    obj.Proxy = ObjectVcarve(obj, name, parentJob)
    return obj
