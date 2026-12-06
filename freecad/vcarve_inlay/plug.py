# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""The inlay plug: the background around the pocket's design, mirrored left to right, V-carved
from Start Depth (the plug's start depth below its top) down to a flat floor at Final Depth. Turned
over like a book page, its walls meet the pocket's walls, its top sits at the start depth inside
the pocket, and its floor stays above the pocket board's surface.

The plug gets a Job of its own: the pocket Job's models and stock mirrored the same way, so the
toolpath lands on the mirrored design."""

import json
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
    PLUG_FLOOR_FRACTION,
    PLUG_RIDGE_CLEARANCE,
    PLUG_START_FRACTION,
    flat,
)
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
                    "Cut the background this far around the design; 0 cuts it out to the edges "
                    "of the stock, otherwise saw the plug off along the boundary before gluing",
                ),
            )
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

    def collectFaces(self, obj):
        pocket = obj.Pocket
        if pocket is None:
            return []
        design = pocket.Proxy.collectFaces(pocket)
        if not design:
            return []
        top = self._top(obj)
        center = FreeCAD.Vector(self._mirrorX(obj, design), 0, 0)
        mirrored = Part.makeCompound(
            [flat.atZ(f.mirror(center, FreeCAD.Vector(1, 0, 0)), top) for f in design]
        )

        if obj.BoundaryOffset.Value > 0:
            boundary = flat.offset(mirrored, obj.BoundaryOffset.Value)
        else:
            # out past the stock's edges far enough that the floor reaches them
            stock = PathUtils.findParentJob(obj).Stock.Shape.BoundBox
            tool = obj.ToolController.Tool
            geom = _Geometry.FromTool(tool, obj.StartDepth.Value, obj.FinalDepth.Value)
            margin = (geom.start - geom.stop) / geom.scale + float(tool.Diameter)
            corners = [
                FreeCAD.Vector(stock.XMin - margin, stock.YMin - margin, top),
                FreeCAD.Vector(stock.XMax + margin, stock.YMin - margin, top),
                FreeCAD.Vector(stock.XMax + margin, stock.YMax + margin, top),
                FreeCAD.Vector(stock.XMin - margin, stock.YMax + margin, top),
            ]
            boundary = Part.Face(Part.makePolygon(corners + corners[:1]))
        return flat.difference(boundary, mirrored).Faces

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
    models = [_mirror(doc, base, x) for base in source.Proxy.baseObjects(source)]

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

    if stock is None:
        solid = source.Stock.Objects[0] if getattr(source.Stock, "Objects", None) else source.Stock
        old = job.Stock
        job.Stock = PathJob.createResourceClone(job, _mirror(doc, solid, x), "Stock", "Stock")
        PathStock.SetupStockObject(job.Stock, PathStock.StockType.Unknown)
        job.Stock.Proxy.execute(job.Stock)
        doc.removeObject(old.Name)
    job.Label = translate("VCarveInlay", "%s Plug") % source.Label
    return job


def Create(name, obj=None, parentJob=None, pocket=None):
    """Create(name, obj=None, parentJob=None, pocket=None) ... a plug fitting pocket."""
    if obj is None:
        obj = FreeCAD.ActiveDocument.addObject("Path::FeaturePython", name)
    obj.Proxy = ObjectVcarvePlug(obj, name, parentJob)
    if pocket is not None:
        obj.Pocket = pocket
        # the Job's controller with the pocket's tool number: its copy in a Job from CreateJob
        number = pocket.ToolController.ToolNumber
        for tc in obj.Proxy.job.Tools.Group:
            if tc.ToolNumber == number:
                obj.ToolController = tc
        obj.Proxy.opUpdateDepths(obj)
    return obj
