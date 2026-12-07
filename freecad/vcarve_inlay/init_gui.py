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


def _isPocket(obj):
    """Whether obj is a V-carve with Flat Bottom on, not a plug."""
    from Path.Op.Vcarve import ObjectVcarve
    from Path.Op.VcarvePlug import ObjectVcarvePlug

    proxy = getattr(obj, "Proxy", None)
    return (
        isinstance(proxy, ObjectVcarve)
        and not isinstance(proxy, ObjectVcarvePlug)
        and getattr(obj, "FlatBottom", False)
    )


def _selectedPocket():
    """The selected V-carve with Flat Bottom on, or the one a selected clearing operation clears
    for; with neither selected, the one picked from those in the document, else None."""
    for obj in FreeCADGui.Selection.getSelection():
        if getattr(getattr(obj, "Proxy", None), "isVcarveClearing", False):
            obj = obj.VCarve
        if _isPocket(obj):
            return obj
    from PySide import QtGui
    from PathScripts import PathUtils

    title = translate("VCarveInlay", "V-carve Inlay Plug")
    parent = FreeCADGui.getMainWindow()
    pockets = [obj for obj in FreeCAD.ActiveDocument.Objects if _isPocket(obj)]
    if not pockets:
        QtGui.QMessageBox.information(
            parent,
            title,
            translate(
                "VCarveInlay",
                "There is no V-carve with Flat Bottom on in this document to make a plug for.\n\n"
                "Turn on Flat Bottom on the V-carve that cuts the pocket, then make its plug.",
            ),
        )
        return None
    names = [f"{obj.Label} ({PathUtils.findParentJob(obj).Label})" for obj in pockets]
    name, ok = QtGui.QInputDialog.getItem(
        parent,
        title,
        translate("VCarveInlay", "Make the plug for the pocket cut by:"),
        names,
        0,
        False,
    )
    return pockets[names.index(name)] if ok else None


class PlugCommand:
    def GetResources(self):
        return {
            "Pixmap": "CAM_Vcarve",
            "MenuText": QT_TRANSLATE_NOOP("VCarveInlay", "V-carve Inlay Plug"),
            "ToolTip": QT_TRANSLATE_NOOP(
                "VCarveInlay",
                "Cut the plug that fits the selected V-carve in a new Job: the pocket's model and "
                "stock, mirrored",
            ),
        }

    def IsActive(self):
        return _hasJob()

    def Activated(self):
        """Make the plug's Job and the plug in it, the way CAM's commands make an operation, and
        open its panel."""
        pocket = _selectedPocket()
        if pocket is None:
            return
        from Path.Main import Job as PathJob
        from Path.Main.Gui import Job as PathJobGui
        from Path.Op import VcarvePlug as plug
        from Path.Op.Gui import Vcarve as gui
        from Path.Op.Gui import VcarvePlug as gui_plug
        from PathScripts import PathUtils

        title = translate("VCarveInlay", "V-carve Inlay Plug")

        def createJob(name, models, template):
            job = PathJob.Create(name, models, template)
            job.ViewObject.Proxy = PathJobGui.ViewProvider(job.ViewObject)
            job.ViewObject.addExtension("Gui::ViewProviderGroupExtensionPython")
            # CAM's new-Job panel deletes the Job on Cancel; this one is already made
            job.ViewObject.Proxy.deleteOnReject = False
            return job

        doc = FreeCAD.ActiveDocument
        doc.openTransaction(title)
        try:
            job = plug.CreateJob(pocket, createJob)
            obj = plug.Create("VcarvePlug", None, job, pocket=pocket)
        except Exception as e:
            doc.abortTransaction()
            doc.recompute()
            FreeCAD.Console.PrintError(f"{title}: {e}\n")
            return
        gui.attach(obj, title, "CAM_Vcarve", gui_plug.TaskPanelOpPage)
        # nor does Cancel on its first panel delete the plug: Undo takes the whole plug back
        obj.ViewObject.Proxy.setDeleteObjectsOnReject(False)
        # the pocket's Job out of the way of the plug's, which lies on top of it
        PathUtils.findParentJob(pocket).ViewObject.Visibility = False
        doc.commitTransaction()
        doc.recompute()
        obj.ViewObject.Document.setEdit(obj.ViewObject, 0)


class Manipulator:
    def modifyMenuBar(self):
        return [{"insert": PLUG, "menuItem": "CAM_Vcarve", "after": ""}]

    def modifyToolBars(self):
        return [{"append": PLUG, "toolBar": "New Operations"}]


if supported():
    FreeCADGui.addCommand(PLUG, PlugCommand())
    FreeCADGui.addWorkbenchManipulator(Manipulator())
