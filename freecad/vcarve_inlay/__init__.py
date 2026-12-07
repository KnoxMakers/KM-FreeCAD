# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Flat-bottom V-carving and inlays for CAM: CAM's V-carve gets a Final Depth that can be a flat
bottom, a clearing operation takes that floor out with an end mill first, and the inlay plug is
cut from the mirrored design in a second Job.

Until CAM has these, this package stands in for it under the module names they will have there,
so a file saved now opens in that FreeCAD without this addon."""

import importlib.abc
import importlib.util
import os
import re
import sys

import FreeCAD

HERE = os.path.dirname(os.path.abspath(__file__))

# the operations need the CAM of FreeCAD 26.3 or later; KM-FreeCAD itself also loads on 1.1
MIN_FREECAD = (26, 3)
# CAM's module names, each served from this package's file
CORE_MODULES = {
    "Path.Op.Vcarve": "vcarve.py",
    "Path.Op.VcarveClearing": "clearing.py",
    "Path.Op.VcarvePlug": "plug.py",
    "Path.Op.Gui.Vcarve": "gui_vcarve.py",
    "Path.Op.Gui.VcarvePlug": "gui_plug.py",
}
PANELS = os.path.join(HERE, "resources", "panels")

# the plug's start depth below its top, and its background floor below that, as fractions of the
# pocket's flat depth: the glue gap under the plug is the rest of the pocket's depth
PLUG_START_FRACTION = 0.5
PLUG_FLOOR_FRACTION = 1.0
# room kept between the plug's top and the tallest ridge the pocket's floor passes leave, as a
# fraction of the pocket's flat depth
PLUG_RIDGE_CLEARANCE = 0.1
# the plug's Boundary Offset leaves this much of the radius of the tool clearing its floor to
# spare beyond the room it needs
PLUG_BOUNDARY_EXTRA = 0.1

# arc discretization for the Voronoi diagram, by the document's units: the pocket and the mirrored
# plug must come out alike, so finer than FreeCAD V-carve's 0.25 mm
DISCRETIZE = {"metric": "0.01 mm", "imperial": "0.0004 in"}

# end mill step over for the clearing operation, percent of its diameter, and the direction of
# its zigzag lines in degrees (Path.Area's default)
CLEARING_STEP_OVER = 40
ZIGZAG_ANGLE = 45

# V-bit step over when it clears a flat floor itself, by the document's units
FLOOR_STEP_OVER = {"metric": "0.5 mm", "imperial": "0.02 in"}

_IMPERIAL_UNITS = {"in", "ft", "mil", "thou"}


def documentIsImperial(doc):
    """documentIsImperial(doc) ... True when doc's unit system measures length in inches or
    feet."""
    names = re.findall(r"\(([^)]*)\)", getattr(doc, "UnitSystem", "") or "")
    return bool(names) and bool(_IMPERIAL_UNITS & set(re.split(r"[\s,/-]+", names[0])))


def unitDefault(values, doc):
    """unitDefault(values, doc) ... the value of values in doc's units, as a Quantity (the Setup
    Sheet shows a prototype's lengths with getUserPreferred)."""
    return FreeCAD.Units.Quantity(values["imperial" if documentIsImperial(doc) else "metric"])


def supported():
    """supported() ... True when this FreeCAD can run the operations."""
    return tuple(int(v) for v in FreeCAD.Version()[:2]) >= MIN_FREECAD


class _CoreModules(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        file = CORE_MODULES.get(name)
        return (
            importlib.util.spec_from_file_location(name, os.path.join(HERE, file)) if file else None
        )


if supported():
    early = [name for name in CORE_MODULES if name in sys.modules]
    if early:
        FreeCAD.Console.PrintWarning(f"V-carve Inlay: CAM's {', '.join(early)} loaded first\n")
    sys.meta_path.insert(0, _CoreModules())
