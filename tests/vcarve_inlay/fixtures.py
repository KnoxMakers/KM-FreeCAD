# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Documents for the tests: a board with a design face on top, Jobs, V-bit and end mill
controllers. Run FreeCADCmd with tests/vcarve_inlay/run.py so freecad.vcarve_inlay imports from
this repo."""

import importlib.util
import os

import Part
import Path.Op

from FreeCAD import Vector
from Path.Main import Job as PathJob
from Path.Tool import Controller as PathToolController
from Path.Tool.toolbit import ToolBit

TOP = 10.0


def coreModule(name):
    """FreeCAD's own Path.Op.<name>, which this package stands in for, as a module of its own."""
    file = os.path.join(os.path.dirname(Path.Op.__file__), f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"core{name}", file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def designFace(z=TOP):
    """A T with a round hole in its stem: wide strokes, a narrow neck and a hole."""
    outline = [(0, 0), (40, 0), (40, 10), (25, 10), (25, 40), (15, 40), (15, 10), (0, 10), (0, 0)]
    outer = Part.makePolygon([Vector(x, y, z) for x, y in outline])
    hole = Part.Wire(Part.makeCircle(2.5, Vector(20, 30, z), Vector(0, 0, -1)))
    return Part.Face([outer, hole])


def controller(doc, shape, number, **props):
    tool = ToolBit.from_shape_id(shape).attach_to_doc(doc=doc)
    for name, value in props.items():
        setattr(tool, name, value)
    tc = PathToolController.Create(f"TC{number}", tool, number)
    tc.HorizFeed = 1000
    tc.VertFeed = 300
    return tc


def vbit(doc, number=1, angle=60, diameter=12.7, tip=0):
    return controller(
        doc, "v-bit.fcstd", number, Diameter=diameter, CuttingEdgeAngle=angle, TipDiameter=tip
    )


def endmill(doc, number=2, diameter=3.175):
    return controller(doc, "endmill.fcstd", number, Diameter=diameter)


def boardJob(doc, name, x=-10, y=-10, length=60, width=60, design=True):
    board = doc.addObject("Part::Feature", f"{name}Board")
    board.Shape = Part.makeBox(length, width, TOP, Vector(x, y, 0))
    models = [board]
    if design:
        face = doc.addObject("Part::Feature", f"{name}Design")
        face.Shape = designFace()
        models.append(face)
    job = PathJob.Create(name, models, None)
    return job
