# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Tests for the flat-bottom V-carve, its clearing operation and the inlay plug. The cuts are
checked by sweeping the tools along the G-code over a grid and comparing the surface left with the
ideal V-carve surface; the inlay is checked by turning the plug over into the pocket."""

import math
import os
import tempfile
import unittest
from types import SimpleNamespace

import numpy

import FreeCAD
import Part
import Path

import fixtures
import heightfield
from Path.Op import PocketShape as CorePocket
from freecad.vcarve_inlay import PLUG_RIDGE_CLEARANCE
from freecad.vcarve_inlay import FLOOR_STEP_OVER, documentIsImperial, flat, unitDefault
from Path.Op import Vcarve as vcarve
from Path.Op import VcarvePlug as plug
from Path.Op import VcarveClearing as clearing

CoreVcarve = fixtures.coreModule("Vcarve")

TOP = fixtures.TOP
DEPTH = 3.0  # pocket flat depth
ANGLE = 60.0
SCALE = 1.0 / math.tan(math.radians(ANGLE / 2))  # depth per unit of inscribed radius
VBIT_RADIUS = 12.7 / 2
CELL = 0.1
SQUARE = [(0, 0), (40, 0), (40, 40), (0, 40), (0, 0)]
TOLERANCE = 0.06  # grid sampling of a 60 degree wall: about cell / 2 * SCALE


def featureZ(path, names=("G1", "G2", "G3")):
    return [c.Parameters["Z"] for c in path.Commands if c.Name in names and "Z" in c.Parameters]


def cutLength(path):
    """Length of the feed moves below the top of the block."""
    points = heightfield._pathPoints(path, 0.1)
    return sum((b - a).Length for a, b in zip(points, points[1:]) if max(a.z, b.z) < TOP)


class InlayTestCase(unittest.TestCase):
    def setUp(self):
        self.doc = FreeCAD.newDocument("VCarveInlayTest")

    def tearDown(self):
        FreeCAD.closeDocument(self.doc.Name)

    def pocketJob(self, flatBottom=True, depth=DEPTH):
        job = fixtures.boardJob(self.doc, "Pocket")
        tc = fixtures.vbit(self.doc)
        job.Tools.Group = [tc]
        op = vcarve.Create("Flat", parentJob=job)
        op.ToolController = tc
        op.BaseShapes = [self.doc.getObject("PocketDesign")]
        op.FlatBottom = flatBottom
        op.setExpression("FinalDepth", None)
        op.FinalDepth = TOP - depth
        self.doc.recompute()
        return job, op

    def addClearing(self, job, op, diameter=3.175, pattern=None):
        """Add an end mill of diameter to op's Clearing tools: (its clearing op, its radius)."""
        tc = fixtures.endmill(self.doc, number=len(job.Tools.Group) + 10, diameter=diameter)
        job.Tools.Group = job.Tools.Group + [tc]
        op.ClearingTools = op.ClearingTools + [tc]
        cl = next(c for c in op.Proxy.clearingOps(op) if c.ToolController == tc)
        if pattern is not None:
            cl.ClearingPattern = pattern
        self.doc.recompute()
        return cl, diameter / 2

    def checkFloor(self, op, surface, ridge):
        """Walls on the ideal surface, nothing below it, the floor within ridge of flat."""
        grid = self.grid()
        ideal, inside, d = self.ideal(grid)
        clear = d > CELL  # away from the outline the grid cannot place exactly
        self.assertLess((ideal - surface)[clear].max(), TOLERANCE, "cut below the surface")
        wall = inside & clear & (TOP - ideal < DEPTH - CELL * SCALE)
        self.assertLess((surface - ideal)[wall].max(), TOLERANCE, "wall left")
        floor = inside & (d > DEPTH / SCALE + CELL)
        highest = (surface - ideal)[floor].max()
        self.assertLess(highest, ridge + TOLERANCE, "floor left")
        return highest

    def ideal(self, grid, depth=DEPTH):
        face = fixtures.designFace()
        inside = heightfield.inside(grid, [face])
        d = heightfield.boundaryDistance(grid, [face])
        cut = numpy.where(inside, numpy.minimum(d * SCALE, depth), 0.0)
        return TOP - cut, inside, d

    def grid(self):
        return heightfield.Grid(-3, -3, 43, 43, CELL)

    def vcut(self, grid, op):
        return heightfield.cut(grid, op.Path, TOP, VBIT_RADIUS, SCALE)


class TestGeometry(InlayTestCase):
    def test_trimmed_medial_ends_on_floor_edge(self):
        """The medial axis cut back at the flat radius ends on the edge of the flat floor."""
        face = fixtures.designFace(0)
        settings = SimpleNamespace(Discretize=FreeCAD.Units.Quantity("0.01 mm"), Colinear=10.0)
        wires = vcarve.ObjectVcarve.buildMedialWires(SimpleNamespace(), settings, [face])[face]
        for radius in (0.5, 1.7, 3.5):
            floor = flat.offset(face, -radius)
            edges = flat.trimmedMedial(wires, radius, lambda r: 0.0, 0.01)
            ends = [w[0].Vertexes[0].Point for w in edges] + [
                w[-1].Vertexes[-1].Point for w in edges
            ]
            outer = [p for p in ends if not floor.isInside(p, 0.01, False)]
            gaps = [min(w.distToShape(Part.Vertex(p))[0] for w in floor.Wires) for p in ends]
            far = [g for g in gaps if g > 0.02]
            # ends either sit on the floor's edge or stop at the outline's corners, at radius 0
            self.assertTrue(len(edges) > 0)
            self.assertLessEqual(len(far), len(outer), (radius, far))

    def test_arc_slivers_straightened(self):
        """An arc a hair long becomes a straight move; real arcs and whole circles stay."""
        start = Path.Command("G1", {"X": 0.5, "Y": 0.0, "Z": 0.0})
        # 0.04 degrees of a 0.5 mm circle: some readers take it for a whole one
        end = (0.5 * math.cos(0.0007), 0.5 * math.sin(0.0007))
        sliver = Path.Command("G3", {"X": end[0], "Y": end[1], "Z": 0.0, "I": -0.5, "J": 0.0})
        quarter = Path.Command("G3", {"X": 0.0, "Y": 0.5, "Z": 0.0, "I": -end[0], "J": -end[1]})
        whole = Path.Command("G3", {"X": 0.0, "Y": 0.5, "Z": 0.0, "I": 0.0, "J": -0.5})
        names = [c.Name for c in vcarve._straightened([start, sliver, quarter, whole], 0.01)]
        self.assertEqual(names, ["G1", "G1", "G3", "G3"])


class TestUnits(InlayTestCase):
    def test_floor_step_over_units(self):
        """The V-bit floor step over defaults in the document's units."""
        for system in self.doc.getEnumerationsOfProperty("UnitSystem"):
            self.doc.UnitSystem = system
            imperial = documentIsImperial(self.doc)
            self.assertEqual(imperial, "(in" in system or "(ft" in system, system)
            expected = FLOOR_STEP_OVER["imperial" if imperial else "metric"]
            self.assertEqual(
                unitDefault(FLOOR_STEP_OVER, self.doc), FreeCAD.Units.Quantity(expected)
            )


class TestFlatBottom(InlayTestCase):
    def test_off_matches_core(self):
        """With Flat Bottom off the copy posts what FreeCAD's V-carve posts from the first cut
        on; it comes in at Clearance Height, which FreeCAD's does not until its fix is in."""
        job, op = self.pocketJob(flatBottom=False)
        core = CoreVcarve.Create("Core", parentJob=job)
        core.ToolController = op.ToolController
        core.BaseShapes = op.BaseShapes
        core.Discretize = op.Discretize.Value
        core.setExpression("FinalDepth", None)
        core.FinalDepth = op.FinalDepth
        self.doc.recompute()
        moves = [c for c in op.Path.Commands if c.Name in ("G0", "G1")][:3]
        self.assertEqual([sorted(c.Parameters) for c in moves], [["Z"], ["X", "Y"], ["Z"]])
        self.assertEqual(moves[0].Parameters["Z"], op.ClearanceHeight.Value)
        mine = [c.toGCode() for c in op.Path.Commands]
        theirs = [c.toGCode() for c in core.Path.Commands]
        cut = lambda gcode: gcode[next(i for i, g in enumerate(gcode) if g.startswith("G1")) :]
        self.assertEqual(cut(mine), cut(theirs))

    def test_surface(self):
        """The walls follow the ideal V-carve surface, the floor is flat at Final Depth up to the
        V-bit's ridges, and nothing is cut below the ideal surface."""
        job, op = self.pocketJob()
        self.checkSurface(op)

    def test_step_down(self):
        """Stepping down cuts each level flat, ending at the same surface."""
        job, op = self.pocketJob()
        op.setExpression("StepDown", None)
        op.StepDown = 1.0
        self.doc.recompute()
        levels = sorted({round(z, 4) for z in featureZ(op.Path) if z < TOP - 0.5})
        for level in (TOP - 1, TOP - 2, TOP - 3):
            self.assertIn(level, levels)
        self.checkSurface(op)

    def checkSurface(self, op):
        self.assertAlmostEqual(min(featureZ(op.Path)), TOP - DEPTH, places=4)
        self.checkFloor(op, self.vcut(self.grid(), op), op.FloorStepOver.Value / 2 * SCALE)

    def test_floor_offset(self):
        """Offset rings on the floor stay under the ridge height the V-carve reports."""
        job, op = self.pocketJob()
        op.FloorPattern = "Offset"
        self.doc.recompute()
        self.checkFloor(op, self.vcut(self.grid(), op), op.FloorLeftover.Value)

    def test_core_leaves_walls(self):
        """FreeCAD's V-carve stopped at the same depth leaves the wide walls uncut: the reason
        for Flat Bottom."""
        job, op = self.pocketJob(flatBottom=False)
        surface = self.vcut(self.grid(), op)
        ideal, inside, d = self.ideal(self.grid())
        wall = inside & (d > CELL) & (TOP - ideal < DEPTH - CELL * SCALE)
        self.assertGreater((surface - ideal)[wall].max(), 1.0)


class TestSketch(InlayTestCase):
    def test_sketch_model(self):
        """A Job whose model is a sketch of closed outlines carves it straight, a nested outline
        being a hole, as when the T's face is the model."""
        sketch = self.doc.addObject("Sketcher::SketchObject", "Sketch")
        face = fixtures.designFace(0)
        for wire in face.Wires:
            for edge in wire.Edges:
                sketch.addGeometry(edge.Curve.trim(edge.FirstParameter, edge.LastParameter))
        self.doc.recompute()
        self.assertEqual(len(sketch.Shape.Faces), 0)
        job = fixtures.PathJob.Create("Job", [sketch], None)
        tc = fixtures.vbit(self.doc)
        job.Tools.Group = [tc]
        op = vcarve.Create("Flat", parentJob=job)
        op.FlatBottom = True
        op.ToolController = tc
        op.setExpression("FinalDepth", None)
        op.FinalDepth = -DEPTH
        self.doc.recompute()
        self.assertAlmostEqual(min(featureZ(op.Path)), -DEPTH, places=4)
        faces = op.Proxy.collectFaces(op)
        self.assertEqual(len(faces), 1)
        self.assertAlmostEqual(faces[0].Area, face.Area, places=3)


class TestSetupSheet(InlayTestCase):
    def test_prototype(self):
        """The Job panel's Setup Sheet can build its prototype of the operation, which has no
        document."""
        from Path.Base import SetupSheet as PathSetupSheet

        PathSetupSheet.RegisterOperation("Vcarve", vcarve.Create, vcarve.SetupProperties)
        prototype = PathSetupSheet._RegisteredOps["Vcarve"].prototype("Vcarve")
        self.assertIn("FlatBottom", prototype.properties)
        for name in vcarve.SetupProperties():
            prototype.getProperty(name).displayString()  # what the Setup Sheet tab shows


class TestOrder(InlayTestCase):
    def test_faces_nearest_first(self):
        """Designs cut in a tour from the design's lower left corner, not in the order they were
        found nor from the origin in their middle."""
        offsets = [0.0, -100.0]  # the origin is at the corner of the first, the nearest
        design = self.doc.addObject("Part::Feature", "Designs")
        design.Shape = Part.makeCompound(
            [fixtures.designFace().translated(FreeCAD.Vector(x, 0, 0)) for x in offsets]
        )
        job, op = self.pocketJob(flatBottom=False)
        op.BaseShapes = [design]
        self.doc.recompute()
        visited = []
        for cmd in op.Path.Commands:
            if cmd.Name == "G1" and "X" in cmd.Parameters:
                design = min(offsets, key=lambda x: abs(cmd.Parameters["X"] - (x + 20)))
                if not visited or visited[-1] != design:
                    visited.append(design)
        self.assertEqual(visited, sorted(offsets))


class TestCoreNames(InlayTestCase):
    def test_saved_as_cam_modules(self):
        """The operations are saved under CAM's module names, so the file opens in a FreeCAD that
        has them without this package, and opens here again as it was."""
        job, op = self.pocketJob()
        clearingOp, _ = self.addClearing(job, op)
        self.assertEqual(type(op.Proxy).__module__, "Path.Op.Vcarve")
        self.assertEqual(type(clearingOp.Proxy).__module__, "Path.Op.VcarveClearing")
        before = [c.toGCode() for c in op.Path.Commands]
        name = op.Name
        file = os.path.join(tempfile.mkdtemp(), "saved.FCStd")
        self.doc.saveAs(file)
        FreeCAD.closeDocument(self.doc.Name)
        self.doc = FreeCAD.openDocument(file)
        op = self.doc.getObject(name)
        self.assertIsInstance(op.Proxy, vcarve.ObjectVcarve)
        self.assertTrue(op.FlatBottom)
        op.touch()
        self.doc.recompute()
        self.assertEqual([c.toGCode() for c in op.Path.Commands], before)

    def test_cam_vcarve_file(self):
        """A V-carve from a file of FreeCAD's own gets the Flat Bottom settings, off, and its plain
        number Discretize as a length."""
        job, op = self.pocketJob(flatBottom=False)
        op.removeProperty("Discretize")
        op.addProperty("App::PropertyFloat", "Discretize", "Path")
        op.Discretize = 0.25
        op.removeProperty("FlatBottom")
        op.Proxy.onDocumentRestored(op)
        self.assertEqual(op.getTypeIdOfProperty("Discretize"), "App::PropertyDistance")
        self.assertAlmostEqual(op.Discretize.Value, 0.25)
        self.assertFalse(op.FlatBottom)


class TestClearing(InlayTestCase):
    def test_clearing(self):
        """The end mill clears the floor first, never touches a wall, and the V-bit cuts less."""
        self.checkClearing("Offset")

    def test_clearing_heights(self):
        """In at Clearance Height, then Safe Height between regions: Clearance only at the ends."""
        job, op = self.pocketJob()
        clearing, _ = self.addClearing(job, op)
        moves = [c for c in clearing.Path.Commands if c.Name in ("G0", "G1")]
        self.assertEqual([sorted(c.Parameters) for c in moves[:3]], [["Z"], ["X", "Y"], ["Z"]])
        self.assertEqual(moves[2].Parameters["Z"], clearing.SafeHeight.Value)
        up = [c for c in moves if c.Parameters.get("Z") == clearing.ClearanceHeight.Value]
        self.assertEqual([moves.index(c) for c in up], [0, len(moves) - 1])

    def test_clearing_zigzag(self):
        """The same with zigzag lines and a pass around the edge."""
        self.checkClearing("ZigZagOffset")

    def checkClearing(self, pattern, floorPattern="ZigZagOffset"):
        job, op = self.pocketJob()
        alone = cutLength(op.Path)
        op.FloorPattern = floorPattern
        cl, radius = self.addClearing(job, op, pattern=pattern)
        self.assertEqual(cl.ToolController, op.ClearingTools[0])
        ops = job.Operations.Group
        self.assertEqual(ops.index(cl), ops.index(op) - 1)
        self.assertAlmostEqual(cl.FinalDepth.Value, TOP - DEPTH, places=4)
        self.assertAlmostEqual(min(featureZ(cl.Path)), TOP - DEPTH, places=4)
        self.assertLess(cutLength(op.Path), alone)

        grid = self.grid()
        ideal, inside, d = self.ideal(grid)
        mill = heightfield.cut(grid, cl.Path, TOP, radius, 0.0, radius)
        self.assertLess((ideal - mill)[d > CELL].max(), TOLERANCE, "end mill cut a wall")
        surface = numpy.minimum(mill, self.vcut(grid, op))
        ridge = op.FloorLeftover.Value
        if floorPattern == "ZigZagOffset":
            self.assertAlmostEqual(ridge, op.FloorStepOver.Value / 2 * SCALE, places=4)
        return op, self.checkFloor(op, surface, ridge)

    def test_floor_none(self):
        """With no V-bit floor passes, what the end mill missed stays, as high as reported."""
        op, highest = self.checkClearing("Offset", "None")
        self.assertGreater(op.FloorLeftover.Value, 0.0)
        self.assertGreater(highest, 0.0)

    def test_clearing_follows(self):
        """The clearing operation follows its V-carve's name, switch and tool, and goes when its
        Clearing tool or Flat Bottom does."""
        job, op = self.pocketJob()
        cl, _ = self.addClearing(job, op)
        op.Label = "Letters"
        op.Active = False
        self.assertEqual(cl.Label, "Letters clearing")
        self.assertFalse(cl.Active)
        name = cl.Name
        op.ClearingTools = []
        self.assertIsNone(self.doc.getObject(name))
        cl, _ = self.addClearing(job, op)
        name = cl.Name
        op.FlatBottom = False
        self.assertIsNone(self.doc.getObject(name))

    def test_two_tools(self):
        """Clearing tools run largest first, each in its own operation before the V-carve; the
        smaller one cuts only where the larger one could not fit, and the V-bit has less left than
        after the larger one alone."""
        job, op = self.pocketJob()
        small, _ = self.addClearing(job, op, diameter=1.5)
        smallAlone = cutLength(small.Path)
        big, _ = self.addClearing(job, op, diameter=6)
        self.assertEqual(op.Proxy.clearingOps(op), [big, small])
        ops = job.Operations.Group
        self.assertEqual(ops[ops.index(op) - 2 : ops.index(op)], [big, small])
        self.assertEqual([c.Label for c in (big, small)], ["Flat clearing 1", "Flat clearing 2"])
        self.assertLess(cutLength(small.Path), smallAlone / 2)
        vbitBoth = cutLength(op.Path)

        grid = self.grid()
        ideal, inside, d = self.ideal(grid)
        cut = numpy.minimum(
            heightfield.cut(grid, big.Path, TOP, 3, 0.0, 3),
            heightfield.cut(grid, small.Path, TOP, 0.75, 0.0, 0.75),
        )
        self.assertLess((ideal - cut)[d > CELL].max(), TOLERANCE, "an end mill cut a wall")
        surface = numpy.minimum(cut, self.vcut(grid, op))
        self.checkFloor(op, surface, op.FloorLeftover.Value)

        op.ClearingTools = [big.ToolController]
        self.assertEqual(op.Proxy.clearingOps(op), [big])
        self.assertEqual(big.Label, "Flat clearing")
        self.doc.recompute()
        self.assertLess(vbitBoth, cutLength(op.Path))

    def test_rest_reaches_corners(self):
        """The smaller tool's region leaves it room to clear all the larger one left in a corner:
        together they clear as much as the smaller one alone could."""
        square = Part.Face(Part.makePolygon([FreeCAD.Vector(x, y, 0) for x, y in SQUARE]))
        big, small = 6.0, 1.5
        bigCleared = clearing.clearedArea(square, big / 2)
        region = flat.rest(square, [bigCleared], small)
        both = flat.makeArea(bigCleared.getShape())
        both.add(clearing.clearedArea(region, small / 2).getShape())
        alone = clearing.clearedArea(square, small / 2).getShape()
        self.assertAlmostEqual(both.getShape().Area, alone.Area, delta=alone.Area * 1e-4)

    def test_stays_on_floor(self):
        """Between cuts on the cleared floor the V-bit feeds straight across it, not up to Safe
        Height and back down, unless the line would leave the floor; nothing is cut below it."""
        job, op = self.pocketJob()
        cl, radius = self.addClearing(job, op, diameter=1.5)
        floor = op.Proxy.flatRegions(op)[0]
        pos, hops = None, []
        for a, b in zip(op.Path.Commands, op.Path.Commands[1:]):
            if a.Name == "G0" and b.Name == "G1" and pos is not None:
                hops.append((pos, vcarve._moved(vcarve._moved(pos, a), b)))
            if a.Name != "G0":
                pos = vcarve._moved(pos, a)
        level = [(a, b) for a, b in hops if abs(a.z - b.z) < 1e-6 and a.z < TOP - DEPTH + 1e-6]
        self.assertFalse([h for h in level if vcarve._onFloor(floor, *h, op.Tolerance)])

        grid = self.grid()
        mill = heightfield.cut(grid, cl.Path, TOP, radius, 0.0, radius)
        self.checkFloor(op, numpy.minimum(mill, self.vcut(grid, op)), op.FloorLeftover.Value)

    def test_rest_machining(self):
        """A plain Pocket before the V-carve counts as cleared; not once it is turned off."""
        job, op = self.pocketJob()
        tc = fixtures.endmill(self.doc, number=7)
        job.Tools.Group = job.Tools.Group + [tc]
        radius = float(tc.Tool.Diameter) / 2
        pocket = CorePocket.Create("Pocket", parentJob=job)
        pocket.ToolController = tc
        pocket.Base = [(self.doc.getObject("PocketDesign"), ["Face1"])]
        pocket.setExpression("FinalDepth", None)
        pocket.FinalDepth = TOP - DEPTH
        pocket.ExtraOffset = DEPTH / SCALE  # shrinks it onto the flat floor
        job.Operations.Group = [pocket, op]
        pocket.Active = False
        self.doc.recompute()
        alone = cutLength(op.Path)
        pocket.Active = True
        op.touch()
        self.doc.recompute()
        self.assertLess(cutLength(op.Path), alone)
        grid = self.grid()
        mill = heightfield.cut(grid, pocket.Path, TOP, radius, 0.0, radius)
        surface = numpy.minimum(mill, self.vcut(grid, op))
        self.checkFloor(op, surface, op.FloorLeftover.Value)


class TestPlug(InlayTestCase):
    def plugJob(self, pocket):
        job = fixtures.boardJob(self.doc, "Plug", design=False)
        tc = fixtures.vbit(self.doc, number=3)
        job.Tools.Group = [tc]
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        op.ToolController = tc
        self.doc.recompute()
        return job, op

    def test_defaults(self):
        """The plug starts half the pocket's depth down and floors a pocket depth below that."""
        _, pocket = self.pocketJob()
        _, op = self.plugJob(pocket)
        self.assertAlmostEqual(op.StartDepth.Value, TOP - DEPTH / 2, places=4)
        self.assertAlmostEqual(op.FinalDepth.Value, TOP - DEPTH * 1.5, places=4)
        self.assertAlmostEqual(min(featureZ(op.Path)), TOP - DEPTH * 1.5, places=4)

    def test_defaults_leftover(self):
        """A pocket floor left with patches standing makes the plug start shallower."""
        pocketJob, pocket = self.pocketJob()
        pocket.FloorPattern = "None"
        self.addClearing(pocketJob, pocket)
        leftover = pocket.FloorLeftover.Value
        self.assertGreater(leftover, DEPTH / 2 - DEPTH * PLUG_RIDGE_CLEARANCE, "test too easy")
        _, op = self.plugJob(pocket)
        start = DEPTH - leftover - DEPTH * PLUG_RIDGE_CLEARANCE
        self.assertAlmostEqual(op.StartDepth.Value, TOP - start, places=4)
        self.assertAlmostEqual(op.StartDepth.Value - op.FinalDepth.Value, DEPTH, places=4)

    def test_fit(self):
        """Turned over like a book page, the plug's walls meet the pocket's walls and nothing of
        the plug reaches below the pocket's surface or floor."""
        _, pocket = self.pocketJob()
        _, op = self.plugJob(pocket)
        grid = self.grid()
        self.checkFit(grid, pocket, op, self.vcut(grid, pocket), self.vcut(grid, op))

    def test_fit_with_clearing(self):
        """The same with end mills clearing both floors."""
        pocketJob, pocket = self.pocketJob()
        pocketMill, radius = self.addClearing(pocketJob, pocket)
        plugJob, op = self.plugJob(pocket)
        plugMill, _ = self.addClearing(plugJob, op)
        self.assertLess(
            plugJob.Operations.Group.index(plugMill), plugJob.Operations.Group.index(op)
        )
        grid = self.grid()

        def surface(vcarve, mill):
            milled = heightfield.cut(grid, mill.Path, TOP, radius, 0.0, radius)
            return numpy.minimum(milled, self.vcut(grid, vcarve))

        self.checkFit(grid, pocket, op, surface(pocket, pocketMill), surface(op, plugMill))

    def test_create_job(self):
        """The plug's own Job: the pocket Job's models and stock mirrored about the design's
        center line, the Mirrors its models and gone with it, its tool controllers, and a plug on
        its V-bit that fits."""
        pocketJob, pocket = self.pocketJob()
        pocketJob.Tools.Group = [fixtures.endmill(self.doc)] + pocketJob.Tools.Group
        pocketJob.Stock.ExtXneg = 2
        pocketJob.Stock.ExtXpos = 7
        self.doc.recompute()
        job = plug.CreateJob(pocket)
        models = job.Proxy.baseObjects(job)
        # the Mirrors are the Job's models themselves, no clones of them
        self.assertEqual(models, job.Model.Group)
        self.assertTrue(all(m.TypeId == "Part::Mirroring" for m in models))
        design = models[1].Shape.BoundBox
        self.assertAlmostEqual(design.XMin, 0, places=6)
        self.assertAlmostEqual(design.XMax, 40, places=6)
        self.assertAlmostEqual(job.Stock.ExtXneg.Value, 7)
        self.assertAlmostEqual(job.Stock.ExtXpos.Value, 2)
        numbers = [tc.ToolNumber for tc in job.Tools.Group]
        self.assertEqual(numbers, [tc.ToolNumber for tc in pocketJob.Tools.Group])
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        self.assertIn(op.ToolController, job.Tools.Group)
        self.assertEqual(op.ToolController.ToolNumber, pocket.ToolController.ToolNumber)
        self.assertAlmostEqual(op.ToolController.Tool.CuttingEdgeAngle.Value, ANGLE)
        self.doc.recompute()
        grid = self.grid()
        self.checkFit(grid, pocket, op, self.vcut(grid, pocket), self.vcut(grid, op))
        # and they go with the Job
        names = [m.Name for m in models]
        job.Proxy.onDelete(job, ())
        self.doc.removeObject(job.Name)
        self.assertEqual([n for n in names if self.doc.getObject(n) is not None], [])

    def test_create_job_reopened(self):
        """In a reopened file the plug's bits still get what the pocket's bits passed through from
        their shapes, such as the stickout, which the Job template leaves out on 26.3."""
        _, pocket = self.pocketJob()
        bit = pocket.ToolController.Tool
        if not hasattr(bit, "Stickout"):  # 26.3 passes it through from the bit's shape, as text
            bit.addProperty("App::PropertyString", "Stickout", "Shape", "From the shape: Stickout")
        bit.Stickout = "1.125 in"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "pocket.FCStd")
        name = pocket.Name
        self.doc.saveAs(path)
        FreeCAD.closeDocument(self.doc.Name)
        self.doc = FreeCAD.openDocument(path)
        pocket = self.doc.getObject(name)
        job = plug.CreateJob(pocket)
        number = pocket.ToolController.ToolNumber
        copy = next(tc for tc in job.Tools.Group if tc.ToolNumber == number).Tool
        self.assertEqual(copy.Stickout, pocket.ToolController.Tool.Stickout)

    def test_create_job_moved(self):
        """The plug's Job mirrors the pocket Job's own copy of the design, moved and scaled as it
        is there, and the plug gets the pocket's clearing end mills, their settings and its
        V-carve settings."""
        pocketJob, pocket = self.pocketJob()
        clone = next(m for m in pocketJob.Model.Group if "PocketDesign" in m.Label)
        # scaled the same in Z, as uneven scales make B-spline faces, and moved back down to TOP
        clone.Scale = FreeCAD.Vector(1.5, 1.5, 1.5)
        clone.Placement.Base = FreeCAD.Vector(7, 3, -TOP / 2)
        pocket.BaseShapes = [clone]
        rough, _ = self.addClearing(pocketJob, pocket, diameter=6)
        self.addClearing(pocketJob, pocket)
        rough.ClearingStepOver = 30
        pocket.FloorPattern = "Offset"
        pocket.FloorAngle = 30
        pocket.FinishingPass = True
        self.doc.recompute()
        job = plug.CreateJob(pocket)
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        self.doc.recompute()
        mirrored = next(m for m in job.Model.Group if "PocketDesign" in m.Label).Shape.BoundBox
        box = clone.Shape.BoundBox
        for a, b in (
            (mirrored.XMin, box.XMin),
            (mirrored.XMax, box.XMax),
            (mirrored.YMin, box.YMin),
        ):
            self.assertAlmostEqual(a, b, places=6)
        numbers = lambda ops: [c.ToolController.ToolNumber for c in ops]  # noqa: E731
        theirs, mine = pocket.Proxy.clearingOps(pocket), op.Proxy.clearingOps(op)
        self.assertEqual(numbers(mine), numbers(theirs))
        self.assertTrue(all(c.ToolController in job.Tools.Group for c in mine))
        self.assertEqual([c.ClearingStepOver for c in mine], [30, 40])
        self.assertEqual(op.FloorPattern, "Offset")
        self.assertEqual(op.FloorAngle.Value, 30)
        self.assertTrue(op.FinishingPass)

    def test_boundary_offset(self):
        """Boundary Offset is measured from the stock's edges, 0 at them, and starts a little past
        the end mill's radius. The edge is open: the end mill clears out to it, and near it the
        V-bit only cleans the floor's corners."""
        pocketJob, pocket = self.pocketJob()
        _, radius = self.addClearing(pocketJob, pocket)
        job = plug.CreateJob(pocket)
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        self.doc.recompute()
        corner = radius * (1 - math.sqrt(0.5))
        self.assertGreaterEqual(op.OpBoundaryOffset.Value, corner)
        self.assertAlmostEqual(op.BoundaryOffset.Value, op.OpBoundaryOffset.Value)
        clearing = op.Proxy.clearingOps(op)[0]
        stock = job.Stock.Shape.BoundBox
        # the end mill reaches the stock's corners, so the V-bit has nothing left out there
        cuts = [c for c in op.Path.Commands if c.Name != "G0" and "X" in c.Parameters]
        self.assertGreater(min(c.Parameters["X"] for c in cuts), stock.XMin + radius)
        # typing a value takes the expression away
        op.setExpression("BoundaryOffset", None)
        for offset in (0, 2, -2):
            op.BoundaryOffset = offset
            self.doc.recompute()
            edge = stock.XMin - offset
            self.assertAlmostEqual(clearing.Path.BoundBox.XMin, edge + radius, places=2)
            wall = (op.StartDepth.Value - op.FinalDepth.Value) * math.tan(math.radians(ANGLE / 2))
            cuts = [c for c in op.Path.Commands if c.Name != "G0" and "X" in c.Parameters]
            self.assertGreaterEqual(min(c.Parameters["X"] for c in cuts), edge - 1e-6)
            near = [c.Parameters["Z"] for c in cuts if c.Parameters["X"] < edge + wall]
            self.assertAlmostEqual(max(near, default=op.FinalDepth.Value), op.FinalDepth.Value)

    def test_boundary_offset_follows_tools(self):
        """Boundary Offset follows the largest clearing tool: wide enough for it to run between
        the design and the open edge all the way round."""
        pocketJob, pocket = self.pocketJob()
        self.addClearing(pocketJob, pocket, diameter=1.5)
        job = plug.CreateJob(pocket)
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        self.doc.recompute()
        small = op.BoundaryOffset.Value
        tc = fixtures.endmill(self.doc, number=20, diameter=12)
        job.Tools.Group = job.Tools.Group + [tc]
        op.ClearingTools = op.ClearingTools + [tc]
        self.doc.recompute()
        self.assertGreater(op.BoundaryOffset.Value, small)
        self.assertAlmostEqual(op.BoundaryOffset.Value, op.OpBoundaryOffset.Value)
        big = op.Proxy.clearingOps(op)[0]
        self.assertAlmostEqual(float(big.ToolController.Tool.Diameter), 12)
        # it runs right round: its passes reach every side of the stock
        box, stock = big.Path.BoundBox, job.Stock.Shape.BoundBox
        for low, high in ((box.XMin, stock.XMin), (box.YMin, stock.YMin)):
            self.assertLess(low, high + 6)
        for high, edge in ((box.XMax, stock.XMax), (box.YMax, stock.YMax)):
            self.assertGreater(high, edge - 6)

    def test_smaller_tool_stays_on_stock(self):
        """Past the stock's edges there is nothing to clean up: the smaller clearing tool leaves
        the corners of the open edge the larger one cannot reach."""
        pocketJob, pocket = self.pocketJob()
        small, smallRadius = self.addClearing(pocketJob, pocket, diameter=1.5)
        self.addClearing(pocketJob, pocket, diameter=6)
        job = plug.CreateJob(pocket)
        op = plug.Create("Plug", parentJob=job, pocket=pocket)
        self.doc.recompute()
        stock = job.Stock.Shape.BoundBox
        small = op.Proxy.clearingOps(op)[-1]
        self.assertAlmostEqual(float(small.ToolController.Tool.Diameter), 2 * smallRadius)
        cuts = [c.Parameters for c in small.Path.Commands if c.Name != "G0" and "X" in c.Parameters]
        self.assertTrue(cuts)
        reach = smallRadius + 1e-6
        for axis, low, high in (("X", stock.XMin, stock.XMax), ("Y", stock.YMin, stock.YMax)):
            values = [c[axis] for c in cuts if axis in c]
            self.assertGreaterEqual(min(values), low - reach)
            self.assertLessEqual(max(values), high + reach)

    def checkFit(self, grid, pocket, op, pocketSurface, plugSurface):
        start = TOP - op.StartDepth.Value
        female = TOP - pocketSurface  # pocket depth below its surface
        cut = TOP - plugSurface  # plug cut depth below its top
        # turned over about the design's center line, x = 20, the plug's x becomes 40 - x
        flipped = numpy.flip(cut, axis=1)
        assert abs(grid.xs[0] + grid.xs[-1] - 40) < 1e-6
        plugDepth = start - flipped  # how far the plug reaches below the pocket's surface

        ideal, inside, d = self.ideal(grid)
        clear = d > 2 * CELL
        self.assertLess((plugDepth - female)[clear].max(), 2 * TOLERANCE, "plug hits the pocket")
        walls = inside & clear & (female < start - CELL * SCALE)
        self.assertLess(numpy.abs(plugDepth - female)[walls].max(), 2 * TOLERANCE, "wall gap")


if __name__ == "__main__":
    unittest.main()
