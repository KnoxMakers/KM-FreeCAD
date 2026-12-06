# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""The clearing operation a flat-bottom V-carve makes for its Clearing tool: an end mill takes out
the flat floor before the V-bit cuts the walls. It is its own operation, placed just before its
V-carve, because an operation has one tool; its settings all live on the V-carve."""

import FreeCAD
import Part
import Path

from Path.Op import Base as PathOp
from PathScripts import PathUtils
from PySide.QtCore import QT_TRANSLATE_NOOP

from freecad.vcarve_inlay import flat

translate = FreeCAD.Qt.translate

PATTERNS = {"Offset": flat.POCKET_OFFSET, "ZigZagOffset": flat.POCKET_ZIGZAG}

# the clearing's own properties that follow its V-carve
FOLLOWED = ("SafeHeight", "ClearanceHeight")


def clearingShapes(vcarve, radius):
    """clearingShapes(vcarve, radius) ... (passes at each depth, keep-down distance) an end mill of
    radius makes clearing vcarve's flat floor, or ([], 0) if it has none."""
    floor, top, floorZ = vcarve.Proxy.flatRegions(vcarve)
    if floor is None or not floor.Faces:
        return [], 0
    mode = PATTERNS[vcarve.ClearingPattern]
    stepover = 2 * radius * vcarve.ClearingStepOver / 100.0
    passes = flat.pocket(floor, radius, stepover, mode, vcarve.ClearingAngle.Value)
    if not passes.Wires:
        return [], 0
    # stay down between offset rings; between zigzag lines a straight link can cut across a
    # curved edge into the wall, so lift
    keepDown = 2 * radius
    if mode == flat.POCKET_ZIGZAG:
        keepDown = 0
        # zigzag lines stop short of the edge: one pass around it, as far out as the end mill
        # reaches
        passes = Part.makeCompound(passes.Wires + flat.offset(floor, -radius).Wires)
    step = vcarve.ClearingStepDown.Value or (top - floorZ)
    depths = PathUtils.depth_params(top, top, top, step, 0.0, floorZ)
    return [flat.atZ(passes, z) for z in depths], keepDown


def clearingPath(shapes, keepDown, safe, clearance, feed=None, vertFeed=None):
    """clearingPath(shapes, keepDown, safe, clearance, feed, vertFeed) ... the G-code for the
    passes of clearingShapes()."""
    params = {
        "shapes": shapes,
        "resume_height": safe,
        "retraction": clearance,
        "return_end": True,
        "preamble": False,
        "sort_mode": 1,
        "threshold": keepDown,
        "verbose": True,
    }
    if feed is not None:
        params["feedrate"] = feed
        params["feedrate_v"] = vertFeed
    return Path.fromShapes(**params)[0]


class ObjectVcarveClearing(PathOp.ObjectOp):
    """Proxy for the clearing operation of a flat-bottom V-carve."""

    isVcarveClearing = True

    def opFeatures(self, obj):
        return (
            PathOp.FeatureTool
            | PathOp.FeatureHeights
            | PathOp.FeatureDepths
            | PathOp.FeatureCoolant
        )

    def initOperation(self, obj):
        obj.addProperty(
            "App::PropertyLink",
            "VCarve",
            "Path",
            QT_TRANSLATE_NOOP("App::Property", "The V-carve whose floor this clears"),
        )
        obj.setEditorMode("VCarve", 1)  # read-only: the V-carve makes and removes it

    def opUpdateDepths(self, obj):
        vcarve = obj.VCarve
        if vcarve is None:
            return
        _, top, floorZ = vcarve.Proxy.flatRegions(vcarve)
        if top is not None:
            obj.OpStartDepth = top
            obj.OpFinalDepth = floorZ

    def opSetDefaultValues(self, obj, job):
        self.opUpdateDepths(obj)

    def opExecute(self, obj):
        vcarve = obj.VCarve
        if vcarve is None:
            Path.Log.error(translate("VCarveInlay", "%s: its V-carve is gone") % obj.Label)
            return
        shapes, keepDown = clearingShapes(vcarve, self.radius)
        if shapes:
            safe, clearance = obj.SafeHeight.Value, obj.ClearanceHeight.Value
            path = clearingPath(shapes, keepDown, safe, clearance, self.horizFeed, self.vertFeed)
            self.commandlist.extend(path.Commands)


def Create(vcarve, tc):
    """Create(vcarve, tc) ... the clearing operation for vcarve with end mill tc, placed just
    before it in its Job, its heights following vcarve's."""
    job = PathUtils.findParentJob(vcarve)
    obj = vcarve.Document.addObject("Path::FeaturePython", "VcarveClearing")
    obj.Proxy = ObjectVcarveClearing(obj, obj.Name, job)
    obj.VCarve = vcarve
    obj.ToolController = tc
    obj.Label = translate("VCarveInlay", "%s clearing") % vcarve.Label
    for prop in FOLLOWED:
        obj.setExpression(prop, f"{vcarve.Name}.{prop}")
    ops = job.Operations
    group = [op for op in ops.Group if op != obj]
    group.insert(group.index(vcarve), obj)
    ops.Group = group
    if FreeCAD.GuiUp:
        from Path.Op.Gui import Vcarve as gui

        gui.attach(obj, "V-carve Clearing", "CAM_Pocket")
    return obj
