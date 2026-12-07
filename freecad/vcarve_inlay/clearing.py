# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""The clearing operations a flat-bottom V-carve makes for its Clearing tools: end mills take out
the flat floor before the V-bit cuts the walls, largest first, each one only what the ones before
it could not reach. Each is its own operation, placed just before its V-carve, because an operation
has one tool; each keeps its own pattern, step over and step down."""

import FreeCAD
import Part
import Path

from Path.Op import Base as PathOp
from PathScripts import PathUtils
from PySide.QtCore import QT_TRANSLATE_NOOP

from freecad.vcarve_inlay import CLEARING_STEP_OVER, ZIGZAG_ANGLE, flat

translate = FreeCAD.Qt.translate

PATTERNS = {"Offset": flat.POCKET_OFFSET, "ZigZagOffset": flat.POCKET_ZIGZAG}

# the clearing's own properties that follow its V-carve
FOLLOWED = ("SafeHeight", "ClearanceHeight")
# each clearing operation's own settings
SETTINGS = ("ClearingPattern", "ClearingAngle", "ClearingStepOver", "ClearingStepDown")


def clearingShapes(op, floor, top, floorZ, radius):
    """clearingShapes(op, floor, top, floorZ, radius) ... (passes at each depth, keep-down distance)
    clearing op's end mill of radius makes over floor from top down to floorZ, or ([], 0)."""
    mode = PATTERNS[op.ClearingPattern]
    stepover = 2 * radius * op.ClearingStepOver / 100.0
    passes = flat.pocket(floor, radius, stepover, mode, op.ClearingAngle.Value)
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
    step = op.ClearingStepDown.Value or (top - floorZ)
    depths = PathUtils.depth_params(top, top, top, step, 0.0, floorZ)
    return [flat.atZ(passes, z) for z in depths], keepDown


def clearedArea(region, radius):
    """clearedArea(region, radius) ... what an end mill of radius clears of region, as Path.Area:
    everywhere it reaches, all but the inside corners. Worked out from the region, not from the
    passes, which takes a fraction of the time."""
    inset = flat.offset(region, -radius)
    if not inset.Faces:
        return None
    # a hair past the walls: taken out of the floor, edges lying on its own make Area fall back to
    # lines and warn
    return flat.makeArea(flat.offset(inset, radius + flat.AREA_ACCURACY))


def clearingPasses(vcarve):
    """clearingPasses(vcarve) ... [(op, passes, keep-down, diameter, cleared)] of vcarve's active
    clearing operations, largest tool first: the first clears what it can of the floor, each one
    after only what those before it could not reach; cleared is what it clears, as Path.Area."""
    floor, top, floorZ = vcarve.Proxy.flatRegions(vcarve)
    if floor is None or not floor.Faces:
        return []
    # past the stock's edges there is nothing for a smaller tool to clean up
    material = vcarve.Proxy.material(vcarve, floorZ)
    result, cleared = [], []
    for op in vcarve.Proxy.clearingOps(vcarve):
        if op.Active and op.ToolController is not None:
            diameter = float(op.ToolController.Tool.Diameter)
            region = flat.rest(floor, cleared, diameter, material=material) if cleared else floor
            shapes, keepDown, area = [], 0, None
            if region is not None and region.Faces:
                shapes, keepDown = clearingShapes(op, region, top, floorZ, diameter / 2)
                area = clearedArea(region, diameter / 2) if shapes else None
            result.append((op, shapes, keepDown, diameter, area))
            if area is not None:
                cleared.append(area)
    return result


def clearingPath(shapes, keepDown, safe, clearance, feed=None, vertFeed=None):
    """clearingPath(shapes, keepDown, safe, clearance, feed, vertFeed) ... the G-code for the
    passes of clearingShapes(): in at Clearance Height, up to Safe Height between regions."""
    params = {
        "shapes": shapes,
        "resume_height": safe,
        "retraction": safe,
        "return_end": True,
        "preamble": False,
        "sort_mode": 1,
        "threshold": keepDown,
        "verbose": True,
    }
    if feed is not None:
        params["feedrate"] = feed
        params["feedrate_v"] = vertFeed
    commands = Path.fromShapes(**params)[0].Commands
    if len(commands) > 1 and commands[0].Name == "G0" and list(commands[0].Parameters) == ["Z"]:
        # up to Clearance Height, over to the first pass, down to Safe Height
        commands[0] = Path.Command("G0", {"Z": clearance})
        commands.insert(2, Path.Command("G0", {"Z": safe}))
    return Path.Path(commands)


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
        self.opOnDocumentRestored(obj)

    def opOnDocumentRestored(self, obj):
        # each clearing operation's own settings; a file from before they were has none
        tip = lambda text: QT_TRANSLATE_NOOP("App::Property", text)  # noqa: E731
        for kind, name, text, default in (
            (
                "App::PropertyEnumeration",
                "ClearingPattern",
                tip("Offset rings, or zigzag lines and a pass around the edge"),
                list(PATTERNS),
            ),
            (
                "App::PropertyAngle",
                "ClearingAngle",
                tip("Direction of the zigzag lines"),
                ZIGZAG_ANGLE,
            ),
            (
                "App::PropertyPercent",
                "ClearingStepOver",
                tip("Step over, percent of the tool's diameter"),
                CLEARING_STEP_OVER,
            ),
            (
                "App::PropertyDistance",
                "ClearingStepDown",
                tip("Depth of each pass; 0 takes the floor in one"),
                0.0,
            ),
        ):
            if not hasattr(obj, name):
                obj.addProperty(kind, name, "Clearing", text)
                setattr(obj, name, default)

    def opOnChanged(self, obj, prop):
        # what it clears changes what its V-carve, and the ones after it, have left to cut
        if prop in SETTINGS + ("ToolController", "Active") and "Restore" not in obj.State:
            vcarve = getattr(obj, "VCarve", None)
            if vcarve is not None:
                vcarve.touch()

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
        mine = [p for p in vcarve.Proxy.clearingPasses(vcarve) if p[0] == obj and p[1]]
        if mine:
            _, shapes, keepDown, _, _ = mine[0]
            safe, clearance = obj.SafeHeight.Value, obj.ClearanceHeight.Value
            path = clearingPath(shapes, keepDown, safe, clearance, self.horizFeed, self.vertFeed)
            self.commandlist.extend(path.Commands)


def Create(vcarve, tc):
    """Create(vcarve, tc) ... a clearing operation for vcarve with end mill tc, its heights
    following vcarve's and its step down the tool's diameter; vcarve places it in its Job."""
    job = PathUtils.findParentJob(vcarve)
    obj = vcarve.Document.addObject("Path::FeaturePython", "VcarveClearing")
    obj.Proxy = ObjectVcarveClearing(obj, obj.Name, job)
    obj.VCarve = vcarve
    obj.ToolController = tc
    obj.ClearingStepDown = tc.Tool.Diameter
    for prop in FOLLOWED:
        obj.setExpression(prop, f"{vcarve.Name}.{prop}")
    if FreeCAD.GuiUp:
        from Path.Op.Gui import Vcarve as gui

        gui.attach(obj, "V-carve Clearing", "CAM_Pocket")
    return obj
