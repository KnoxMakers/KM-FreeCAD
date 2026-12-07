# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""The inlay plug: the background around the pocket's design, mirrored left to right, V-carved
from Start Depth (the plug's start depth below its top) down to a flat floor at Final Depth. Turned
over like a book page, its walls meet the pocket's walls, its top sits at the start depth inside
the pocket, and its floor stays above the pocket board's surface.

The plug gets a Job of its own: the pocket Job's models and stock mirrored the same way, so the
toolpath lands on the mirrored design."""

import json
import math
import os
import tempfile

import FreeCAD
import Part
import Path

from Path.Main import Job as PathJob
from Path.Main import Stock as PathStock
from Path.Op import Base as PathOp
from PathScripts import PathUtils
from PySide.QtCore import QT_TRANSLATE_NOOP

from freecad.vcarve_inlay import (
    PLUG_BOUNDARY_EXTRA,
    PLUG_FLOOR_FRACTION,
    PLUG_RIDGE_CLEARANCE,
    PLUG_START_FRACTION,
    flat,
)
from Path.Op import VcarveClearing as clearing
from Path.Op.Vcarve import ObjectVcarve, _Geometry

translate = FreeCAD.Qt.translate


class ObjectVcarvePlug(ObjectVcarve):
    """Proxy for the inlay plug operation."""

    def opFeatures(self, obj):
        return (
            PathOp.FeatureTool
            | PathOp.FeatureHeights
            | PathOp.FeatureDepths
            | PathOp.FeatureStepDown
            | PathOp.FeatureCoolant
        )

    def setupAdditionalProperties(self, obj):
        super().setupAdditionalProperties(obj)
        if not hasattr(obj, "Pocket"):
            obj.addProperty(
                "App::PropertyLink",
                "Pocket",
                "Inlay",
                QT_TRANSLATE_NOOP("App::Property", "The V-carve pocket this plug fits"),
            )
            obj.addProperty(
                "App::PropertyDistance",
                "BoundaryOffset",
                "Inlay",
                QT_TRANSLATE_NOOP(
                    "App::Property",
                    "Clear the background this far past the stock's edges; 0 stops at the edges, "
                    "less than 0 stays inside them. The edge is open: the V-bit cuts no wall there",
                ),
            )
        if not hasattr(obj, "OpBoundaryOffset"):
            obj.addProperty(
                "App::PropertyDistance",
                "OpBoundaryOffset",
                "Op Values",
                QT_TRANSLATE_NOOP(
                    "App::Property",
                    "Boundary Offset worked out for the largest tool clearing the floor: room to "
                    "run between the design and the open edge all the way round and to reach the "
                    "stock's corners",
                ),
            )
        obj.setEditorMode("OpBoundaryOffset", 1)  # read-only
        obj.FlatBottom = True
        obj.setEditorMode("FlatBottom", 2)  # hide: a plug always has a floor

    def _pocketDepth(self, obj):
        """The pocket's flat depth below its top, or None without a pocket."""
        pocket = obj.Pocket
        if pocket is None:
            return None
        faces = pocket.Proxy.collectFaces(pocket)
        if not faces:
            return None
        return pocket.Proxy.materialTop(pocket, faces) - pocket.Proxy.geometry(pocket, faces).stop

    def _top(self, obj):
        job = PathUtils.findParentJob(obj)
        return job.Proxy.modelBoundBox(job).ZMax

    def _mirrorX(self, obj, design):
        """The line the design turns over about: the mirror of the Job's models, else the
        design's center line."""
        job = PathUtils.findParentJob(obj)
        for base in job.Proxy.baseObjects(job):
            if base.TypeId == "Part::Mirroring":
                return base.Base.x
        return designCenterX(design)

    def _design(self, obj, top):
        """The pocket's design turned over onto the plug at height top, or None."""
        pocket = obj.Pocket
        design = pocket.Proxy.collectFaces(pocket) if pocket is not None else []
        if not design:
            return None
        center = FreeCAD.Vector(self._mirrorX(obj, design), 0, 0)
        return Part.makeCompound(
            [flat.atZ(f.mirror(center, FreeCAD.Vector(1, 0, 0)), top) for f in design]
        )

    def collectFaces(self, obj):
        top = self._top(obj)
        mirrored = self._design(obj, top)
        if mirrored is None:
            return []
        boundary = Part.Face(self._boundary(obj, top))
        return flat.difference(boundary, mirrored).Faces

    def _boundary(self, obj, top):
        """The outer edge of the background, Boundary Offset past the stock's edges and out by
        the wall the V-bit would cut there: it is open, so the floor runs out to the offset."""
        geom = self.geometry(obj, None)
        d = obj.BoundaryOffset.Value + (geom.start - geom.stop) / geom.scale
        stock = PathUtils.findParentJob(obj).Stock.Shape.BoundBox
        return Part.makePolygon(_corners(stock, d, top))

    def openBoundary(self, obj):
        return self._boundary(obj, self._top(obj))

    def material(self, obj, z):
        # past the stock's edges there is nothing to cut: the V-bit leaves it to the end mill
        stock = PathUtils.findParentJob(obj).Stock.Shape.BoundBox
        return Part.Face(Part.makePolygon(_corners(stock, 0, z)))

    def _boundaryOffset(self, obj):
        """How far past the stock's edges the largest tool clearing the floor needs the open edge:
        far enough to run between the design's walls and the edge all the way round, and to
        reach the stock's corners from the edge's square corners, plus a little."""
        ops = [op for op in self.clearingOps(obj) if op.Active and op.ToolController]
        radius = float(ops[0].ToolController.Tool.Diameter) / 2 if ops else self.floorRadius(obj)
        design = self._design(obj, self._top(obj))
        if design is None:
            return radius * (1 + PLUG_BOUNDARY_EXTRA)
        geom = self.geometry(obj, None)
        wall = (geom.start - geom.stop) / geom.scale
        box, stock = design.BoundBox, PathUtils.findParentJob(obj).Stock.Shape.BoundBox
        gap = (
            min(
                box.XMin - stock.XMin,
                stock.XMax - box.XMax,
                box.YMin - stock.YMin,
                stock.YMax - box.YMax,
            )
            - wall
        )
        corner = radius * (1 - math.sqrt(0.5))
        return max(2 * radius - gap, corner) + radius * PLUG_BOUNDARY_EXTRA

    def geometry(self, obj, faces):
        stepDown = abs(obj.StepDown.Value)
        tool = obj.ToolController.Tool
        return _Geometry.FromTool(tool, obj.StartDepth.Value, obj.FinalDepth.Value, stepDown)

    def materialTop(self, obj, faces):
        return self._top(obj)

    def opUpdateDepths(self, obj):
        depth = self._pocketDepth(obj)
        top = self._top(obj)
        if depth is None:
            obj.OpStartDepth = top
            obj.OpFinalDepth = PathUtils.findParentJob(obj).Stock.Shape.BoundBox.ZMin
            return
        # the plug's top has to clear what the pocket's floor passes leave standing
        room = depth - obj.Pocket.FloorLeftover.Value - depth * PLUG_RIDGE_CLEARANCE
        obj.OpStartDepth = top - min(depth * PLUG_START_FRACTION, room)
        obj.OpFinalDepth = obj.OpStartDepth.Value - depth * PLUG_FLOOR_FRACTION
        offset = self._boundaryOffset(obj)
        if not Path.Geom.isRoughly(obj.OpBoundaryOffset.Value, offset):
            obj.OpBoundaryOffset = offset

    def opSetDefaultValues(self, obj, job):
        self.opUpdateDepths(obj)

    def opExecute(self, obj):
        self._checkFit(obj)
        super().opExecute(obj)

    def _checkFit(self, obj):
        pocket = obj.Pocket
        if pocket is None:
            Path.Log.error(translate("VCarveInlay", "%s: pick the pocket it fits") % obj.Label)
            return
        depth = self._pocketDepth(obj)
        start = self._top(obj) - obj.StartDepth.Value
        room = None if depth is None else depth - pocket.FloorLeftover.Value
        if room is not None and start >= room:
            Path.Log.warning(
                translate(
                    "VCarveInlay",
                    "%s: start depth %.3f leaves no glue gap: the pocket is %.3f deep and its "
                    "floor passes leave up to %.3f standing, so the plug would sit on them "
                    "before its walls meet the pocket's",
                )
                % (obj.Label, start, depth, pocket.FloorLeftover.Value)
            )
        if obj.FinalDepth.Value >= obj.StartDepth.Value:
            Path.Log.warning(
                translate(
                    "VCarveInlay",
                    "%s: Final Depth must be below Start Depth, or the plug's floor hits the "
                    "pocket board's surface",
                )
                % obj.Label
            )
        mine, theirs = obj.ToolController.Tool, pocket.ToolController.Tool
        for prop in ("CuttingEdgeAngle", "TipDiameter"):
            if not Path.Geom.isRoughly(getattr(mine, prop).Value, getattr(theirs, prop).Value):
                Path.Log.warning(
                    translate("VCarveInlay", "%s: its V-bit's %s differs from the pocket's")
                    % (obj.Label, prop)
                )


def _corners(box, d, z):
    """The closed outline of box grown by d in XY, at z."""
    xs, ys = (box.XMin - d, box.XMax + d), (box.YMin - d, box.YMax + d)
    corners = [FreeCAD.Vector(xs[i], ys[j], z) for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]
    return corners + corners[:1]


def designCenterX(design):
    box = Part.makeCompound(design).BoundBox
    return (box.XMin + box.XMax) / 2.0


def _mirror(doc, base, x):
    """A mirror of base about the YZ plane through x."""
    obj = doc.addObject("Part::Mirroring", "Mirror")
    obj.Source = base
    obj.Normal = FreeCAD.Vector(1, 0, 0)
    obj.Base = FreeCAD.Vector(x, 0, 0)
    obj.Label = translate("VCarveInlay", "%s mirrored") % base.Label
    obj.recompute()
    if obj.ViewObject:
        obj.ViewObject.Visibility = False
    return obj


def _stockTemplate(stock, x):
    """The template of stock mirrored about x, None for a stock made from a solid."""
    attrs = PathStock.TemplateAttributes(stock)
    kind = attrs.get("create")
    if kind == PathStock.StockType.FromBase:
        attrs["xneg"], attrs["xpos"] = attrs["xpos"], attrs["xneg"]
        for key in ("posX", "posY", "posZ", "rotX", "rotY", "rotZ", "rotW"):
            attrs.pop(key, None)
    elif kind in (PathStock.StockType.CreateBox, PathStock.StockType.CreateCylinder):
        box = stock.Shape.BoundBox
        attrs["posX"] += 2 * x - box.XMin - box.XMax
    else:
        return None
    return attrs


def CreateJob(pocket, create=PathJob.Create):
    """CreateJob(pocket, create=PathJob.Create) ... a Job for pocket's plug, made by
    create(name, models, templateFile): pocket's Job's models and stock mirrored about the design's
    center line, and the rest of its settings and tool controllers."""
    source = PathUtils.findParentJob(pocket)
    design = pocket.Proxy.collectFaces(pocket)
    if not design:
        raise ValueError(translate("VCarveInlay", "%s has no design to fit") % pocket.Label)
    doc = source.Document
    x = designCenterX(design)
    # the Job's own copies of its models, scaled and placed as they are in it
    models = [_mirror(doc, model, x) for model in source.Model.Group]
    for model, base in zip(models, source.Proxy.baseObjects(source)):
        model.Label = translate("VCarveInlay", "%s mirrored") % base.Label

    attrs = source.Proxy.templateAttrs(source)
    attrs[PathJob.JobTemplate.ToolController] = [
        tc.Proxy.templateAttrs(tc) for tc in source.Tools.Group
    ]
    attrs[PathJob.JobTemplate.SetupSheet] = source.Proxy.setupSheet.templateAttributes()
    stock = _stockTemplate(source.Stock, x)
    if stock:
        attrs[PathJob.JobTemplate.Stock] = stock
    with tempfile.TemporaryDirectory() as folder:
        template = os.path.join(folder, "job_plug.json")
        with open(template, "w") as fp:
            json.dump(source.Proxy.setupSheet.encodeTemplateAttributes(attrs), fp)
        job = create("Job", models, template)

    # each Mirror is the Job's model itself, kept in its Model group and taken down with the Job,
    # rather than hidden behind a clone of it
    for clone in list(job.Model.Group):
        mirror = next((m for m in models if m in (getattr(clone, "Objects", None) or [])), None)
        if mirror is not None:
            job.Model.removeObject(clone)
            doc.removeObject(clone.Name)
            mirror.addProperty("App::PropertyString", "PathResource")
            mirror.PathResource = "Model"
            job.Model.addObject(mirror)

    if stock is None:
        solid = source.Stock.Objects[0] if getattr(source.Stock, "Objects", None) else source.Stock
        old = job.Stock
        job.Stock = PathJob.createResourceClone(job, _mirror(doc, solid, x), "Stock", "Stock")
        PathStock.SetupStockObject(job.Stock, PathStock.StockType.Unknown)
        job.Stock.Proxy.execute(job.Stock)
        doc.removeObject(old.Name)
    for tc in source.Tools.Group:
        copy = _jobController(job, tc)
        if copy is not None:
            _copyPassedThrough(tc.Tool, copy.Tool)
    job.Label = translate("VCarveInlay", "%s Plug") % source.Label
    return job


def _copyPassedThrough(bit, copy):
    """Give copy the properties bit's shape passed through that the Job template left out, such as
    the tool holder and stickout on 26.3, so the plug's tools are the pocket's."""
    for name in bit.PropertiesList:
        if not hasattr(copy, name) and bit.getGroupOfProperty(name) == "Shape":
            kind, doc = bit.getTypeIdOfProperty(name), bit.getDocumentationOfProperty(name)
            copy.addProperty(kind, name, "Shape", doc)
            setattr(copy, name, getattr(bit, name))


# the pocket's settings the plug cuts with too
POCKET_SETTINGS = (
    "StepDown",
    "FloorPattern",
    "FloorAngle",
    "FloorStepOver",
    "OptimizeMovements",
    "FinishingPass",
    "FinishingPassZOffset",
    "Discretize",
    "Colinear",
    "Tolerance",
)


def _jobController(job, tc):
    """The controller of job with tc's tool number: its copy in a Job from CreateJob."""
    return next((c for c in job.Tools.Group if c.ToolNumber == tc.ToolNumber), None)


def Create(name, obj=None, parentJob=None, pocket=None):
    """Create(name, obj=None, parentJob=None, pocket=None) ... a plug fitting pocket."""
    if obj is None:
        obj = FreeCAD.ActiveDocument.addObject("Path::FeaturePython", name)
    obj.Proxy = ObjectVcarvePlug(obj, name, parentJob)
    if pocket is not None:
        obj.Pocket = pocket
        job = obj.Proxy.job
        obj.ToolController = _jobController(job, pocket.ToolController) or obj.ToolController
        for prop in POCKET_SETTINGS:
            if hasattr(pocket, prop):
                setattr(obj, prop, getattr(pocket, prop))
        # the pocket's end mills, each with its settings; setting them makes the clearing ops
        tools = [_jobController(job, tc) for tc in pocket.ClearingTools]
        obj.ClearingTools = [tc for tc in tools if tc is not None]
        theirs = {op.ToolController.ToolNumber: op for op in pocket.Proxy.clearingOps(pocket)}
        for op in obj.Proxy.clearingOps(obj):
            source = theirs.get(op.ToolController.ToolNumber)
            if source is not None:
                for prop in clearing.SETTINGS:
                    setattr(op, prop, getattr(source, prop))
        obj.Proxy.opUpdateDepths(obj)
        obj.BoundaryOffset = obj.OpBoundaryOffset
        # follows the clearing tools; typing a value takes the expression away
        obj.setExpression("BoundaryOffset", "OpBoundaryOffset")
    return obj
