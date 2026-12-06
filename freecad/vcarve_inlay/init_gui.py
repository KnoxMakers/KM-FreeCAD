# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Adds the inlay plug command to the CAM workbench, under CAM_Vcarve in its menu and in its New
Operations toolbar; CAM_Vcarve itself is this package's V-carve. The command loads the operation
only when used, so FreeCAD starts no slower."""

import FreeCAD
import FreeCADGui

from PySide.QtCore import QT_TRANSLATE_NOOP

from freecad.vcarve_inlay import supported

translate = FreeCAD.Qt.translate

PLUG = "VCarveInlay_Plug"


def _hasJob():
    doc = FreeCAD.ActiveDocument
    return doc is not None and any(
        type(getattr(o, "Proxy", None)).__name__ == "ObjectJob" for o in doc.Objects
    )


def _selectedPocket():
    """The selected V-carve with Flat Bottom on, else None after saying why."""
    from Path.Op.Vcarve import ObjectVcarve
    from Path.Op.VcarvePlug import ObjectVcarvePlug

    for obj in FreeCADGui.Selection.getSelection():
        proxy = getattr(obj, "Proxy", None)
        if isinstance(proxy, ObjectVcarve) and not isinstance(proxy, ObjectVcarvePlug):
            if obj.FlatBottom:
                return obj
    FreeCAD.Console.PrintWarning(
        translate("VCarveInlay", "Select a V-carve with Flat Bottom on first.") + "\n"
    )
    return None


def _create(title, name, factory, pageClass, pixmap, job):
    """Make an operation in job with CAM's view provider and task panel, the way CAM's commands
    do, and open its panel."""
    from Path.Op import Base as PathOp
    from PathScripts import PathUtils
    from PySide import QtGui

    from Path.Op.Gui import Vcarve as gui

    doc = FreeCAD.ActiveDocument
    doc.openTransaction(f"Create {title}")
    try:
        obj = factory(name, None, job)
    except (PathUtils.PathNoTCExistsException, PathOp.PathNoTCException):
        doc.abortTransaction()
        doc.recompute()
        message = translate("VCarveInlay", "Job %s has no tool controller with a V-bit. Add one.")
        QtGui.QMessageBox.warning(FreeCADGui.getMainWindow(), title, message % job.Label)
        return None
    except Exception as e:
        doc.abortTransaction()
        FreeCAD.Console.PrintError(f"{title}: {e}\n")
        return None
    gui.attach(obj, title, pixmap, pageClass)
    doc.commitTransaction()
    obj.ViewObject.Document.setEdit(obj.ViewObject, 0)
    return obj


class _Command:
    def __init__(self, pixmap, menuText, toolTip):
        self.resources = {"Pixmap": pixmap, "MenuText": menuText, "ToolTip": toolTip}

    def GetResources(self):
        return self.resources

    def IsActive(self):
        return _hasJob()


class PlugCommand(_Command):
    def Activated(self):
        pocket = _selectedPocket()
        if pocket is None:
            return
        from PathScripts import PathUtils

        from Path.Op import VcarvePlug as plug
        from Path.Op.Gui import VcarvePlug as gui_plug

        own = PathUtils.findParentJob(pocket)
        jobs = [j for j in PathUtils.GetJobs() if j != own]
        if not jobs:
            FreeCAD.Console.PrintWarning(
                translate("VCarveInlay", "Make a second Job for the plug's board first.") + "\n"
            )
            return
        if len(jobs) > 1:
            # CAM's chooser picks the selected pocket's own Job
            FreeCADGui.Selection.clearSelection()
            job = PathUtils.UserInput.chooseJob(jobs)
            if job is None:
                return
        else:
            job = jobs[0]

        def factory(name, obj=None, parentJob=None):
            return plug.Create(name, obj, parentJob, pocket=pocket)

        page = gui_plug.TaskPanelOpPage
        _create("V-carve Inlay Plug", "VcarvePlug", factory, page, "CAM_Vcarve", job)


class Manipulator:
    def modifyMenuBar(self):
        return [{"insert": PLUG, "menuItem": "CAM_Vcarve", "after": ""}]

    def modifyToolBars(self):
        return [{"append": PLUG, "toolBar": "New Operations"}]


if supported():
    FreeCADGui.addCommand(
        PLUG,
        PlugCommand(
            "CAM_Vcarve",
            QT_TRANSLATE_NOOP("VCarveInlay", "V-carve Inlay Plug"),
            QT_TRANSLATE_NOOP(
                "VCarveInlay",
                "Cut the plug that fits the selected V-carve, mirrored, in another Job's board",
            ),
        ),
    )
    FreeCADGui.addWorkbenchManipulator(Manipulator())
