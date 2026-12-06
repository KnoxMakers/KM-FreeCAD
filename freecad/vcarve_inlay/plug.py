# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""The inlay plug: the background around the pocket's design, mirrored left to right, V-carved
from Start Depth (the plug's start depth below its top) down to a flat floor at Final Depth. Turned
over like a book page, its walls meet the pocket's walls, its top sits at the start depth inside
the pocket, and its floor stays above the pocket board's surface."""

import FreeCAD
import Part
import Path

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

    def collectFaces(self, obj):
        pocket = obj.Pocket
        if pocket is None:
            return []
        design = pocket.Proxy.collectFaces(pocket)
        if not design:
            return []
        top = self._top(obj)
        box = Part.makeCompound(design).BoundBox
        center = FreeCAD.Vector((box.XMin + box.XMax) / 2.0, 0, 0)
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


def Create(name, obj=None, parentJob=None, pocket=None):
    """Create(name, obj=None, parentJob=None, pocket=None) ... a plug fitting pocket."""
    if obj is None:
        obj = FreeCAD.ActiveDocument.addObject("Path::FeaturePython", name)
    obj.Proxy = ObjectVcarvePlug(obj, name, parentJob)
    if pocket is not None:
        obj.Pocket = pocket
        obj.Proxy.opUpdateDepths(obj)
    return obj
