# SPDX-License-Identifier: LGPL-2.1-or-later
# SPDX-FileCopyrightText: 2026 Billy Huddleston <billy@ivdc.com>

"""Task panel for the inlay plug: the V-carve page without the Flat Bottom switch (a plug always
has a floor), plus the pocket it fits and how far past the stock to cut."""

import FreeCAD
import FreeCADGui

from Path.Base.Gui import Util as PathGuiUtil
from PathScripts import PathUtils
from PySide import QtGui

from Path.Op.Gui import Vcarve as gui_vcarve
from Path.Op.Vcarve import ObjectVcarve
from Path.Op.VcarvePlug import ObjectVcarvePlug

translate = FreeCAD.Qt.translate


def pockets(obj):
    """pockets(obj) ... the flat-bottom V-carves in other Jobs a plug can fit."""
    job = PathUtils.findParentJob(obj)
    return [
        op
        for op in obj.Document.Objects
        if isinstance(getattr(op, "Proxy", None), ObjectVcarve)
        and not isinstance(op.Proxy, ObjectVcarvePlug)
        and op.FlatBottom
        and PathUtils.findParentJob(op) != job
    ]


class TaskPanelOpPage(gui_vcarve.TaskPanelOpPage):
    """Page controller for the plug."""

    def initPage(self, obj):
        super().initPage(obj)
        self.boundaryOffsetSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.boundaryOffset, obj, "BoundaryOffset"
        )

    def getForm(self):
        form = super().getForm()
        form.flatBottomEnabled.setChecked(True)
        form.flatBottomEnabled.setVisible(False)
        layout = form.findChild(QtGui.QFormLayout, "formLayout")
        form.pocket = QtGui.QComboBox()
        form.pocket.setToolTip(translate("VCarveInlay", "The V-carve pocket this plug fits"))
        layout.insertRow(0, translate("VCarveInlay", "Pocket"), form.pocket)
        form.boundaryOffset = FreeCADGui.UiLoader().createWidget("Gui::QuantitySpinBox")
        form.boundaryOffset.setToolTip(
            translate(
                "VCarveInlay",
                "Clear the background this far past the stock's edges; 0 stops at the edges, less "
                "than 0 stays inside them. The edge is open: the V-bit cuts no wall there",
            )
        )
        layout.insertRow(1, translate("VCarveInlay", "Boundary offset"), form.boundaryOffset)
        return form

    def updateFormConditionalState(self, form):
        super().updateFormConditionalState(form)
        form.flatBottomEnabled.setVisible(False)

    def getFields(self, obj):
        super().getFields(obj)
        pocket = self.form.pocket.currentData()
        if pocket is not None and obj.Pocket != pocket:
            obj.Pocket = pocket
        self.boundaryOffsetSpinBox.updateProperty()

    def setFields(self, obj):
        super().setFields(obj)
        self.form.pocket.blockSignals(True)
        self.form.pocket.clear()
        for op in pockets(obj):
            self.form.pocket.addItem(f"{op.Label} ({PathUtils.findParentJob(op).Label})", op)
            if op == obj.Pocket:
                self.form.pocket.setCurrentIndex(self.form.pocket.count() - 1)
        self.form.pocket.blockSignals(False)
        self.boundaryOffsetSpinBox.updateWidget()

    def getSignalsForUpdate(self, obj):
        signals = super().getSignalsForUpdate(obj)
        signals.append(self.form.pocket.currentIndexChanged)
        signals.append(self.form.boundaryOffset.editingFinished)
        return signals
