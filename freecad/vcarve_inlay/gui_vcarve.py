# SPDX-License-Identifier: LGPL-2.1-or-later

# ***************************************************************************
# *   Copyright (c) 2017 sliptonic <shopinthewoods@gmail.com>               *
# *                                                                         *
# *   This program is free software; you can redistribute it and/or modify  *
# *   it under the terms of the GNU Lesser General Public License (LGPL)    *
# *   as published by the Free Software Foundation; either version 2 of     *
# *   the License, or (at your option) any later version.                   *
# *   for detail see the LICENCE text file.                                 *
# *                                                                         *
# *   This program is distributed in the hope that it will be useful,       *
# *   but WITHOUT ANY WARRANTY; without even the implied warranty of        *
# *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the         *
# *   GNU Library General Public License for more details.                  *
# *                                                                         *
# *   You should have received a copy of the GNU Library General Public     *
# *   License along with this program; if not, write to the Free Software   *
# *   Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  *
# *   USA                                                                   *
# *                                                                         *
# ***************************************************************************

# Copied from FreeCAD's Path/Op/Gui/Vcarve.py (main 62e65b752c8) and loaded in its place as
# Path.Op.Gui.Vcarve. Changed: the Flat Bottom controls and the panel file, and view providers that
# take a V-carve's clearing operation with it.

import os

import FreeCAD
import FreeCADGui
import Path

import PathGui  # noqa: F401  CAM's icons and panels
from Path.Base.Gui import Util as PathGuiUtil
from Path.Op.Gui import Base as PathOpGui
from PathScripts import PathUtils
from Path.Op import Vcarve as vcarve
from Path.Op import VcarveClearing as clearing
from Path.Op.Gui import Selection as PathSelection
from PySide import QtCore, QtGui

from freecad.vcarve_inlay import PANELS

__title__ = "CAM Vcarve Operation UI"
__author__ = "sliptonic (Brad Collette)"
__url__ = "https://www.freecad.org"
__doc__ = "Vcarve operation page controller and command implementation."

# There is a bug in logging library. To enable debugging - set True also in Op/Vcarve.py

if False:
    Path.Log.setLevel(Path.Log.Level.DEBUG, Path.Log.thisModule())
    Path.Log.trackModule(Path.Log.thisModule())
else:
    Path.Log.setLevel(Path.Log.Level.INFO, Path.Log.thisModule())

translate = FreeCAD.Qt.translate


class TaskPanelBaseGeometryPage(PathOpGui.TaskPanelBaseGeometryPage):
    """Enhanced base geometry page to also allow special base objects."""

    def super(self):
        return super(TaskPanelBaseGeometryPage, self)

    def addBaseGeometry(self, selection):
        Path.Log.track(selection)
        added = False
        shapes = self.obj.BaseShapes
        for sel in selection:
            base = sel.Object
            if base in shapes:
                Path.Log.notice(
                    (translate("CAM", "Base shape %s already in the list") + "\n")
                    % (sel.Object.Label)
                )
                continue
            if base.isDerivedFrom("Part::Part2DObject"):
                if sel.HasSubObjects:
                    # selectively add some elements of the drawing to the Base
                    for sub in sel.SubElementNames:
                        if "Vertex" in sub:
                            Path.Log.info("Ignoring vertex")
                        else:
                            self.obj.Proxy.addBase(self.obj, base, sub)
                else:
                    # when adding an entire shape to BaseShapes we can take its sub shapes out of Base
                    self.obj.Base = [(p, el) for p, el in self.obj.Base if p != base]
                    shapes.append(base)
                    self.obj.BaseShapes = shapes
                added = True

        if not added:
            # user wants us to engrave an edge of face of a base model
            Path.Log.info("  call default")
            base = self.super().addBaseGeometry(selection)
            added = added or base

        return added

    def setFields(self, obj):
        self.super().setFields(obj)
        self.form.baseList.blockSignals(True)
        for shape in self.obj.BaseShapes:
            item = QtGui.QListWidgetItem(shape.Label)
            item.setData(self.super().DataObject, shape)
            item.setData(self.super().DataObjectSub, None)
            self.form.baseList.addItem(item)
        self.form.baseList.blockSignals(False)

    def updateBase(self):
        Path.Log.track()
        shapes = []
        for i in range(self.form.baseList.count()):
            item = self.form.baseList.item(i)
            obj = item.data(self.super().DataObject)
            sub = item.data(self.super().DataObjectSub)
            if not sub:
                shapes.append(obj)
        Path.Log.debug("Setting new base shapes: %s -> %s" % (self.obj.BaseShapes, shapes))
        self.obj.BaseShapes = shapes
        return self.super().updateBase()


class TaskPanelToolControllerPage(PathOpGui.TaskPanelToolControllerPage):
    """Tool Controller page that reports Vcarve's v-bit tool requirement."""

    def getFields(self, obj):
        try:
            super(TaskPanelToolControllerPage, self).getFields(obj)
        except PathUtils.PathNoTCExistsException:
            title = translate("CAM", "No valid toolcontroller")
            message = translate(
                "CAM",
                "This operation requires a tool controller with a v-bit tool",
            )
            self.show_error_message(title, message)


def _addFlatControls(form):
    """The floor and Clearing tool controls, under the Flat bottom check box."""
    tr = lambda text: translate("VCarveInlay", text)  # noqa: E731
    quantity = lambda: FreeCADGui.UiLoader().createWidget("Gui::QuantitySpinBox")  # noqa: E731
    layout = form.findChild(QtGui.QFormLayout, "formLayout")

    form.floorPattern = QtGui.QComboBox()
    form.floorPattern.addItems(list(vcarve.FLOOR_PATTERNS))
    form.floorPattern.setToolTip(
        tr("How the V-bit clears what is left of the floor; None leaves it")
    )
    form.floorPatternLabel = QtGui.QLabel(tr("Floor pattern"))
    layout.addRow(form.floorPatternLabel, form.floorPattern)
    form.floorAngle = quantity()
    form.floorAngle.setToolTip(tr("Direction of the V-bit's zigzag lines"))
    form.floorAngleLabel = QtGui.QLabel(tr("Floor angle"))
    layout.addRow(form.floorAngleLabel, form.floorAngle)
    # step over after the pattern it spaces
    layout.takeRow(form.floorStepOver)
    layout.addRow(form.floorStepOverLabel, form.floorStepOver)
    form.restMachining = QtGui.QCheckBox(tr("Rest machining"))
    form.restMachining.setToolTip(
        tr("Leave what earlier operations in the Job already cleared down to the floor")
    )
    layout.addRow(form.restMachining)

    form.clearingGroup = QtGui.QGroupBox(tr("Clearing tool"))
    group = QtGui.QFormLayout(form.clearingGroup)
    form.clearingTool = QtGui.QComboBox()
    form.clearingTool.setToolTip(
        tr("End mill that clears the flat floor first, in its own operation before this one")
    )
    group.addRow(tr("Tool"), form.clearingTool)
    form.clearingPattern = QtGui.QComboBox()
    form.clearingPattern.addItems(list(clearing.PATTERNS))
    form.clearingPattern.setToolTip(tr("Offset rings or zigzag lines"))
    group.addRow(tr("Pattern"), form.clearingPattern)
    form.clearingAngle = quantity()
    form.clearingAngle.setToolTip(tr("Direction of the zigzag lines"))
    form.clearingAngleLabel = QtGui.QLabel(tr("Angle"))
    group.addRow(form.clearingAngleLabel, form.clearingAngle)
    form.clearingStepOver = QtGui.QSpinBox()
    form.clearingStepOver.setRange(1, 100)
    form.clearingStepOver.setSuffix(" %")
    form.clearingStepOver.setToolTip(tr("Step over, percent of the clearing tool's diameter"))
    group.addRow(tr("Step over"), form.clearingStepOver)
    form.clearingStepDown = quantity()
    form.clearingStepDown.setToolTip(tr("Depth of each clearing pass; 0 takes the floor in one"))
    group.addRow(tr("Step down"), form.clearingStepDown)
    form.layout().insertWidget(1, form.clearingGroup)


class TaskPanelOpPage(PathOpGui.TaskPanelPage):
    """Page controller class for the Vcarve operation."""

    def initPage(self, obj):
        self.discretizeSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.discretize, obj, "Discretize"
        )
        self.finishingPassZOffsetSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.finishingPassZOffset, obj, "FinishingPassZOffset"
        )
        self.floorStepOverSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.floorStepOver, obj, "FloorStepOver"
        )
        self.floorAngleSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.floorAngle, obj, "FloorAngle"
        )
        self.clearingAngleSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.clearingAngle, obj, "ClearingAngle"
        )
        self.clearingStepDownSpinBox = PathGuiUtil.QuantitySpinBox(
            self.form.clearingStepDown, obj, "ClearingStepDown"
        )

    def getForm(self):
        """getForm() ... returns UI"""
        form = FreeCADGui.PySideUic.loadUi(os.path.join(PANELS, "PageOpVcarveFlat.ui"))
        _addFlatControls(form)
        self.updateFormConditionalState(form)
        return form

    def updateFormConditionalState(self, form):
        """
        Update conditional form controls - i.e settings that should be
        visible only under certain conditions (other settings enabled, etc).
        """

        if form.finishingPassEnabled.isChecked():
            form.finishingPassZOffset.setVisible(True)
            form.finishingPassZOffsetLabel.setVisible(True)
        else:
            form.finishingPassZOffset.setVisible(False)
            form.finishingPassZOffsetLabel.setVisible(False)

        flatBottom = form.flatBottomEnabled.isChecked()
        floorPasses = form.floorPattern.currentText() != "None"
        for widget in (form.floorPattern, form.floorPatternLabel, form.restMachining):
            widget.setVisible(flatBottom)
        for widget in (form.floorStepOver, form.floorStepOverLabel):
            widget.setVisible(flatBottom and floorPasses)
        floorZigZag = flatBottom and form.floorPattern.currentText() == "ZigZagOffset"
        form.floorAngle.setVisible(floorZigZag)
        form.floorAngleLabel.setVisible(floorZigZag)
        form.clearingGroup.setVisible(flatBottom)
        clearing = form.clearingTool.currentData() is not None
        for widget in (form.clearingPattern, form.clearingStepOver, form.clearingStepDown):
            widget.setEnabled(clearing)
        zigzag = form.clearingPattern.currentText() == "ZigZagOffset"
        form.clearingAngle.setVisible(zigzag)
        form.clearingAngleLabel.setVisible(zigzag)

    def updateFormCallback(self):
        return self.updateFormConditionalState(self.form)

    def registerSignalHandlers(self, obj):
        """Register signal handlers to update conditiona UI states"""

        self.form.finishingPassEnabled.stateChanged.connect(self.updateFormCallback)
        self.form.flatBottomEnabled.stateChanged.connect(self.updateFormCallback)
        for combo in (self.form.floorPattern, self.form.clearingTool, self.form.clearingPattern):
            combo.currentIndexChanged.connect(self.updateFormCallback)

    def getFields(self, obj):
        """getFields(obj) ... transfers values from UI to obj's properties"""
        self.discretizeSpinBox.updateProperty()
        if obj.Colinear != self.form.colinearFilter.value():
            obj.Colinear = self.form.colinearFilter.value()

        if obj.FinishingPass != self.form.finishingPassEnabled.isChecked():
            obj.FinishingPass = self.form.finishingPassEnabled.isChecked()

        if obj.OptimizeMovements != self.form.optimizeMovementsEnabled.isChecked():
            obj.OptimizeMovements = self.form.optimizeMovementsEnabled.isChecked()

        self.finishingPassZOffsetSpinBox.updateProperty()

        if obj.FlatBottom != self.form.flatBottomEnabled.isChecked():
            obj.FlatBottom = self.form.flatBottomEnabled.isChecked()
        self.floorStepOverSpinBox.updateProperty()
        self.floorAngleSpinBox.updateProperty()
        self.clearingAngleSpinBox.updateProperty()
        self.clearingStepDownSpinBox.updateProperty()
        for prop, widget in (
            ("FloorPattern", self.form.floorPattern),
            ("ClearingPattern", self.form.clearingPattern),
        ):
            if getattr(obj, prop) != widget.currentText():
                setattr(obj, prop, widget.currentText())
        if obj.RestMachining != self.form.restMachining.isChecked():
            obj.RestMachining = self.form.restMachining.isChecked()
        if obj.ClearingStepOver != self.form.clearingStepOver.value():
            obj.ClearingStepOver = self.form.clearingStepOver.value()
        if obj.ClearingTool != self.form.clearingTool.currentData():
            obj.ClearingTool = self.form.clearingTool.currentData()
            self.clearingStepDownSpinBox.updateWidget()

    def setFields(self, obj):
        """setFields(obj) ... transfers obj's property values to UI"""
        self.discretizeSpinBox.updateWidget()
        self.form.colinearFilter.setValue(obj.Colinear)
        self.form.finishingPassEnabled.setChecked(obj.FinishingPass)
        self.form.optimizeMovementsEnabled.setChecked(obj.OptimizeMovements)

        self.finishingPassZOffsetSpinBox.updateWidget()

        self.form.flatBottomEnabled.setChecked(obj.FlatBottom)
        self.floorStepOverSpinBox.updateWidget()
        self.floorAngleSpinBox.updateWidget()
        self.clearingAngleSpinBox.updateWidget()
        self.clearingStepDownSpinBox.updateWidget()
        self.form.floorPattern.setCurrentText(obj.FloorPattern)
        self.form.clearingPattern.setCurrentText(obj.ClearingPattern)
        self.form.restMachining.setChecked(obj.RestMachining)
        self.form.clearingStepOver.setValue(obj.ClearingStepOver)
        combo = self.form.clearingTool
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(translate("VCarveInlay", "None"), None)
        for tc in PathUtils.findParentJob(obj).Tools.Group:
            if not hasattr(tc.Tool, "CuttingEdgeAngle"):
                combo.addItem(tc.Label, tc)
        combo.setCurrentIndex(max(0, combo.findData(obj.ClearingTool)))
        combo.blockSignals(False)

        self.updateFormConditionalState(self.form)

    def getSignalsForUpdate(self, obj):
        """getSignalsForUpdate(obj) ... return list of signals for updating obj"""
        signals = []
        signals.append(self.form.discretize.editingFinished)
        signals.append(self.form.colinearFilter.editingFinished)
        signals.append(self.form.finishingPassEnabled.stateChanged)
        signals.append(self.form.finishingPassZOffset.editingFinished)

        signals.append(self.form.optimizeMovementsEnabled.stateChanged)
        signals.append(self.form.flatBottomEnabled.stateChanged)
        signals.append(self.form.floorStepOver.editingFinished)
        signals.append(self.form.floorPattern.currentIndexChanged)
        signals.append(self.form.floorAngle.editingFinished)
        signals.append(self.form.restMachining.stateChanged)
        signals.append(self.form.clearingTool.currentIndexChanged)
        signals.append(self.form.clearingPattern.currentIndexChanged)
        signals.append(self.form.clearingAngle.editingFinished)
        signals.append(self.form.clearingStepOver.editingFinished)
        signals.append(self.form.clearingStepDown.editingFinished)

        return signals

    def taskPanelBaseGeometryPage(self, obj, features):
        """taskPanelBaseGeometryPage(obj, features) ... return page for adding base geometries."""
        return TaskPanelBaseGeometryPage(obj, features)

    def taskPanelToolControllerPage(self, obj, features):
        """taskPanelToolControllerPage(obj, features) ... Vcarve requires a v-bit
        tool, so report that requirement if an incompatible tool controller is
        selected."""
        return TaskPanelToolControllerPage(obj, features)


# CAM's selection gate for each operation, by the gate of the CAM operation it is like
GATES = {"V-carve Inlay Plug": "Vcarve", "V-carve Clearing": "Pocket"}


class ViewProvider(PathOpGui.ViewProvider):
    """CAM's operation view provider for the plug and the clearing operation, which deletes an
    operation's clearing operation with it. A V-carve keeps CAM's own; its clearing operation goes
    when it sees the V-carve gone."""

    def getSelectionFactory(self):
        return PathSelection.select(GATES.get(self.OpName, self.OpName))

    def onDelete(self, vobj, arg2=None):
        obj = vobj.Object
        clearing = obj.Proxy.clearingOp(obj)
        if clearing is not None:
            clearing.Proxy.deleting = True
            obj.Document.removeObject(clearing.Name)
        return super().onDelete(vobj, arg2)


class ClearingViewProvider(ViewProvider):
    def canDelete(self, obj):
        # its V-carve deletes it along with itself, so deleting the V-carve needs no asking
        return obj == self.vobj.Object.VCarve

    def setEdit(self, vobj=None, mode=0):
        vcarve = (vobj or self.vobj).Object.VCarve
        if mode == 0 and vcarve is not None:
            view = vcarve.ViewObject
            QtCore.QTimer.singleShot(0, lambda: view.Document.setEdit(view, 0))
        return False

    def updateData(self, obj, prop):
        super().updateData(obj, prop)
        if prop != "VCarve" or obj.VCarve is not None or obj.Document.Restoring:
            return
        if not getattr(obj.Proxy, "deleting", False):
            # its V-carve was deleted: go with it once that is done
            obj.Proxy.deleting = True
            doc, name = obj.Document, obj.Name
            QtCore.QTimer.singleShot(0, lambda: doc.getObject(name) and doc.removeObject(name))

    def onDelete(self, vobj, arg2=None):
        # deleting it turns off its V-carve's clearing tool
        obj = vobj.Object
        obj.Proxy.deleting = True
        if obj.VCarve is not None:
            obj.VCarve.ClearingTool = None
        return PathOpGui.ViewProvider.onDelete(self, vobj, arg2)


def attach(obj, title, pixmap, page=None):
    """attach(obj, title, pixmap, page) ... give obj CAM's operation view provider and panel."""
    if page is None:
        page = TaskPanelOpPage
    res = PathOpGui.CommandResources(title, None, page, pixmap, title, None, title)
    isClearing = getattr(obj.Proxy, "isVcarveClearing", False)
    cls = ClearingViewProvider if isClearing else ViewProvider
    obj.ViewObject.Proxy = cls(obj.ViewObject, res)
    obj.ViewObject.Visibility = True
    return obj.ViewObject.Proxy


Command = PathOpGui.SetupOperation(
    "Vcarve",
    vcarve.Create,
    TaskPanelOpPage,
    "CAM_Vcarve",
    QtCore.QT_TRANSLATE_NOOP("CAM_Vcarve", "Vcarve"),
    QtCore.QT_TRANSLATE_NOOP("CAM_Vcarve", "Creates a medial line engraving toolpath"),
    vcarve.SetupProperties,
)
