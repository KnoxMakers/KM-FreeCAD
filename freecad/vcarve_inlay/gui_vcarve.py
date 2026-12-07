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
from Path.Tool.Gui import Controller as PathToolControllerGui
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


class _TabbedForm(QtGui.QWidget):
    """CAM's Tool Controller form as the V-carve tab, beside the Clearing tab. CAM's code finds
    the widgets of its form on this one as on its own."""

    def __init__(self, core, clearingTab):
        super().__init__()
        self.core = core
        self.tabs = QtGui.QTabWidget()
        self.tabs.addTab(core, translate("VCarveInlay", "V-carve"))
        self.tabs.addTab(clearingTab, translate("VCarveInlay", "Clearing"))
        layout = QtGui.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs)

    def __getattr__(self, name):
        # only asked for what this widget lacks: the widgets of CAM's form
        core = self.__dict__.get("core")
        if core is None:
            raise AttributeError(name)
        return getattr(core, name)


class _ClearingTab(QtGui.QWidget):
    """The Clearing tab, filled again each time it shows."""

    shown = None

    def showEvent(self, event):
        super().showEvent(event)
        if self.shown is not None:
            self.shown()


class TaskPanelToolControllerPage(PathOpGui.TaskPanelToolControllerPage):
    """Tool Controller page that reports Vcarve's v-bit tool requirement, with the clearing tools'
    controllers on a tab of their own beside CAM's page for the V-bit."""

    def getForm(self):
        tr = lambda text: translate("VCarveInlay", text)  # noqa: E731
        tab = _ClearingTab()
        grid = QtGui.QGridLayout(tab)
        tab.passes = QtGui.QComboBox()
        tab.passes.setToolTip(tr("The clearing tool to set, largest first"))
        tab.controller = QtGui.QComboBox()
        tab.controller.setToolTip(tr("The tool controller it cuts with; pick another to swap it"))
        tab.coolant = QtGui.QComboBox()
        for row, (label, widget) in enumerate(
            (
                (tr("Clearing tool"), tab.passes),
                (tr("Tool controller"), tab.controller),
                (tr("Coolant mode"), tab.coolant),
            )
        ):
            widget.setSizeAdjustPolicy(QtGui.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            widget.setMinimumContentsLength(12)
            grid.addWidget(QtGui.QLabel(label), row, 0)
            grid.addWidget(widget, row, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(4, 1)
        self.clearingTab = tab
        return _TabbedForm(super().getForm(), tab)

    def initPage(self, obj):
        super().initPage(obj)
        self.clearingEditor = None
        tab = self.clearingTab
        tab.shown = lambda: self._clearingTab(obj)
        tab.passes.activated.connect(lambda _: self._clearingTab(obj, tab.passes.currentData()))
        tab.controller.activated.connect(lambda _: self._swapClearingTool(obj))
        tab.coolant.activated.connect(lambda _: self._clearingCoolant())

    def setFields(self, obj):
        super().setFields(obj)
        self._clearingTab(obj)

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
        if self.clearingEditor is not None:
            self.clearingEditor.updateToolController()

    def showClearing(self, obj, op):
        """Show op's controller on the Clearing tab."""
        self.form.tabs.setCurrentWidget(self.clearingTab)
        self._clearingTab(obj, op)

    def _clearingOp(self):
        return self.clearingTab.passes.currentData()

    def _clearingTab(self, obj, op=None):
        """Fill the Clearing tab for op, else the clearing tool picked before, else the first."""
        tab = self.clearingTab
        ops = obj.Proxy.clearingOps(obj)
        self.form.tabs.setTabEnabled(1, bool(ops))
        op = op if op in ops else self._clearingOp() if self._clearingOp() in ops else None
        op = op or (ops[0] if ops else None)
        for widget in (tab.passes, tab.controller, tab.coolant):
            widget.blockSignals(True)
            widget.clear()
        for number, each in enumerate(ops, 1):
            tool = each.ToolController.Tool
            tab.passes.addItem(f"{number} · {tool.Label} ({tool.Diameter.UserString})", each)
        if op is not None:
            tab.passes.setCurrentIndex(ops.index(op))
            others = [each.ToolController for each in ops if each != op]
            for tc in PathUtils.findParentJob(obj).Tools.Group:
                if not hasattr(tc.Tool, "CuttingEdgeAngle") and tc not in others:
                    tab.controller.addItem(tc.Label, tc)
            tab.controller.setCurrentIndex(max(0, tab.controller.findData(op.ToolController)))
            tab.coolant.addItems(PathUtils.findParentJob(obj).SetupSheet.CoolantModes)
            tab.coolant.setCurrentText(op.CoolantMode)
        for widget in (tab.passes, tab.controller, tab.coolant):
            widget.blockSignals(False)
        self._clearingEditor(op.ToolController if op is not None else None)

    def _clearingEditor(self, tc):
        """CAM's own controller editor for tc, in place of the one shown before."""
        old = self.clearingEditor
        if old is not None and old.obj == tc:
            return
        if old is not None:
            old.updateToolController()
            old.controller.hide()
            old.controller.setParent(None)
            old.controller.deleteLater()
        self.clearingEditor = None
        if tc is None:
            return
        editor = PathToolControllerGui.ToolControllerEditor(tc, False, self.setDirty, True, True)
        editor.updateUi()
        editor.setupUi()
        editor.controller.tcOperationCountLabel.hide()
        self.clearingTab.layout().addWidget(editor.controller, 3, 0, 1, 2)
        self.clearingEditor = editor

    def _swapClearingTool(self, obj):
        op, tc = self._clearingOp(), self.clearingTab.controller.currentData()
        if op is None or tc is None or tc == op.ToolController:
            return
        old = op.ToolController
        if self.clearingEditor is not None:
            self.clearingEditor.updateToolController()
        op.ToolController = tc
        obj.ClearingTools = [tc if each == old else each for each in obj.ClearingTools]
        self._clearingTab(obj, op)
        self.setDirty()

    def _clearingCoolant(self):
        op = self._clearingOp()
        if op is not None and op.CoolantMode != self.clearingTab.coolant.currentText():
            op.CoolantMode = self.clearingTab.coolant.currentText()
            self.setDirty()


class _ElidedLabel(QtGui.QLabel):
    """A one-line label that shortens its text in the middle to fit."""

    def __init__(self):
        super().__init__()
        self.full = ""
        self.setMinimumWidth(1)

    def setText(self, text):
        self.full = text
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        metrics = self.fontMetrics()
        super().setText(metrics.elidedText(self.full, QtCore.Qt.ElideMiddle, self.width()))
        self.setToolTip(self.full)


class _RefreshingComboBox(QtGui.QComboBox):
    """A combo box that fills itself again each time it drops down: tools added to the Job while
    the panel is open show up."""

    refresh = None

    def showPopup(self):
        if self.refresh is not None:
            self.refresh()
        super().showPopup()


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

    form.clearingGroup = QtGui.QGroupBox(tr("Clearing tools"))
    group = QtGui.QFormLayout(form.clearingGroup)
    form.clearingTools = QtGui.QTableWidget(0, 2)
    form.clearingTools.setHorizontalHeaderLabels([tr("Tool"), tr("Diameter")])
    form.clearingTools.setToolTip(
        tr(
            "End mills that clear the flat floor first, largest first, each in its own operation "
            "and each only where the ones before it could not reach"
        )
    )
    form.clearingTools.verticalHeader().setVisible(False)
    # long tool names on one line, shortened in the middle
    form.clearingTools.setWordWrap(False)
    form.clearingTools.setTextElideMode(QtCore.Qt.ElideMiddle)
    form.clearingTools.setSelectionBehavior(QtGui.QAbstractItemView.SelectRows)
    form.clearingTools.setSelectionMode(QtGui.QAbstractItemView.SingleSelection)
    form.clearingTools.setEditTriggers(QtGui.QAbstractItemView.NoEditTriggers)
    header = form.clearingTools.horizontalHeader()
    header.setHighlightSections(False)  # Qt colors a selected row's column headers as selected
    header.setSectionResizeMode(0, QtGui.QHeaderView.Stretch)
    header.setSectionResizeMode(1, QtGui.QHeaderView.ResizeToContents)
    buttons = QtGui.QHBoxLayout()
    form.clearingAdd = _RefreshingComboBox()
    form.clearingAdd.setToolTip(tr("Add one of the Job's end mills"))
    form.clearingEdit = QtGui.QPushButton(tr("Edit"))
    form.clearingEdit.setToolTip(
        tr("The selected tool's controller: feeds, speed, tool, on the Tool Controller tab")
    )
    form.clearingRemove = QtGui.QPushButton(tr("Remove"))
    buttons.addWidget(form.clearingAdd, 1)
    buttons.addWidget(form.clearingEdit)
    buttons.addWidget(form.clearingRemove)
    group.addRow(buttons)
    group.addRow(form.clearingTools)
    form.clearingSelected = _ElidedLabel()  # a long tool name must not widen the panel
    form.clearingSelected.setEnabled(False)  # dimmed: it names the tool the rows below set
    group.addRow(form.clearingSelected)
    form.clearingSettings = QtGui.QStackedWidget()
    group.addRow(form.clearingSettings)
    form.layout().insertWidget(1, form.clearingGroup)


class _ClearingSettings(QtGui.QWidget):
    """The pattern, angle, step over and step down of one clearing operation, in fields of its own
    bound once: a spin box bound to one property after another widens its margin each time, and
    its text soon slides out of sight."""

    def __init__(self, op, changed):
        super().__init__()
        tr = lambda text: translate("VCarveInlay", text)  # noqa: E731
        quantity = lambda: FreeCADGui.UiLoader().createWidget("Gui::QuantitySpinBox")  # noqa: E731
        self.op = op
        self.pattern = QtGui.QComboBox()
        self.pattern.addItems(list(clearing.PATTERNS))
        self.pattern.setToolTip(tr("Offset rings or zigzag lines"))
        self.angle = quantity()
        self.angle.setToolTip(tr("Direction of the zigzag lines"))
        self.angleLabel = QtGui.QLabel(tr("Angle"))
        self.stepOver = QtGui.QSpinBox()
        self.stepOver.setRange(1, 100)
        self.stepOver.setSuffix(" %")
        self.stepOver.setToolTip(tr("Step over, percent of the tool's diameter"))
        self.stepDown = quantity()
        self.stepDown.setToolTip(tr("Depth of each pass; 0 takes the floor in one"))
        layout = QtGui.QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addRow(tr("Pattern"), self.pattern)
        layout.addRow(self.angleLabel, self.angle)
        layout.addRow(tr("Step over"), self.stepOver)
        layout.addRow(tr("Step down"), self.stepDown)
        self.angleBox = PathGuiUtil.QuantitySpinBox(self.angle, op, "ClearingAngle")
        self.stepDownBox = PathGuiUtil.QuantitySpinBox(self.stepDown, op, "ClearingStepDown")
        self.pattern.setCurrentText(op.ClearingPattern)
        self.stepOver.setValue(op.ClearingStepOver)
        self.angleBox.updateWidget()
        self.stepDownBox.updateWidget()
        self._zigzag()
        self.pattern.currentIndexChanged.connect(self._zigzag)
        for signal in (
            self.pattern.currentIndexChanged,
            self.angle.editingFinished,
            self.stepOver.editingFinished,
            self.stepDown.editingFinished,
        ):
            signal.connect(changed)

    def _zigzag(self):
        zigzag = self.pattern.currentText() == "ZigZagOffset"
        self.angle.setVisible(zigzag)
        self.angleLabel.setVisible(zigzag)

    def keep(self):
        """Set the operation from the fields."""
        try:
            if self.op.Document is None:
                return
        except ReferenceError:  # deleted
            return
        self.angleBox.updateProperty()
        self.stepDownBox.updateProperty()
        if self.op.ClearingPattern != self.pattern.currentText():
            self.op.ClearingPattern = self.pattern.currentText()
        if self.op.ClearingStepOver != self.stepOver.value():
            self.op.ClearingStepOver = self.stepOver.value()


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
        self.clearingOp = None  # the clearing operation selected in the list
        self.clearingPages = {}  # its settings, and every other's, by operation name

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
        for widget in (form.floorPattern, form.floorPatternLabel):
            widget.setVisible(flatBottom)
        for widget in (form.floorStepOver, form.floorStepOverLabel):
            widget.setVisible(flatBottom and floorPasses)
        floorZigZag = flatBottom and form.floorPattern.currentText() == "ZigZagOffset"
        form.floorAngle.setVisible(floorZigZag)
        form.floorAngleLabel.setVisible(floorZigZag)
        form.clearingGroup.setVisible(flatBottom)
        selected = form.clearingTools.currentRow() >= 0
        form.clearingRemove.setEnabled(selected)
        form.clearingEdit.setEnabled(selected)
        form.clearingSelected.setVisible(selected)
        form.clearingSettings.setVisible(selected)

    def updateFormCallback(self):
        return self.updateFormConditionalState(self.form)

    def registerSignalHandlers(self, obj):
        """Register signal handlers to update conditiona UI states"""

        self.form.finishingPassEnabled.stateChanged.connect(self.updateFormCallback)
        self.form.flatBottomEnabled.stateChanged.connect(self.updateFormCallback)
        self.form.floorPattern.currentIndexChanged.connect(self.updateFormCallback)
        # another row, not only another column of the same one
        self.form.clearingTools.currentCellChanged.connect(
            lambda row, _, before, __: row != before and self._showClearing(obj)
        )
        self.form.clearingAdd.activated.connect(lambda index: self._addClearing(obj, index))
        self.form.clearingAdd.refresh = lambda: self._clearingChoices(obj)
        self.form.clearingRemove.clicked.connect(lambda: self._removeClearing(obj))
        self.form.clearingEdit.clicked.connect(lambda: self._editClearing(obj))

    def _clearingRows(self, obj, select=None):
        """List the Clearing tools, largest first, selecting the one with select's operation, else
        the one selected before."""
        ops = obj.Proxy.clearingOps(obj)
        # a clearing operation opened from the tree shows its own tool
        opened = obj.Document.getObject(getattr(obj.Proxy, "openClearing", "") or "")
        obj.Proxy.openClearing = None
        current = select or opened or self.clearingOp
        table = self.form.clearingTools
        table.blockSignals(True)
        table.setRowCount(len(ops))
        for row, op in enumerate(ops):
            tc = op.ToolController
            table.setItem(row, 0, QtGui.QTableWidgetItem(tc.Label))
            item = QtGui.QTableWidgetItem(tc.Tool.Diameter.UserString)
            item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            table.setItem(row, 1, item)
        rows = len(ops)
        table.setFixedHeight(
            table.horizontalHeader().height()
            + max(rows, 1) * table.verticalHeader().defaultSectionSize()
            + 4
        )
        row = ops.index(current) if current in ops else (0 if ops else -1)
        table.setCurrentCell(row, 0)
        table.blockSignals(False)
        self._clearingChoices(obj)
        self._showClearing(obj)

    def _clearingChoices(self, obj):
        """Offer the Job's end mills not in the list yet: those it has now."""
        combo = self.form.clearingAdd
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(translate("VCarveInlay", "Add tool…"), None)
        for tc in PathUtils.findParentJob(obj).Tools.Group:
            if not hasattr(tc.Tool, "CuttingEdgeAngle") and tc not in obj.ClearingTools:
                combo.addItem(tc.Label, tc)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _keepClearing(self):
        """Set every clearing operation from its fields."""
        for page in self.clearingPages.values():
            page.keep()

    def _showClearing(self, obj):
        """Show the selected clearing operation's settings under the list."""
        ops = obj.Proxy.clearingOps(obj)
        row = self.form.clearingTools.currentRow()
        self.clearingOp = ops[row] if 0 <= row < len(ops) else None
        stack = self.form.clearingSettings
        # the settings of operations no longer in the list go
        names = {op.Name for op in ops}
        for name in [n for n in self.clearingPages if n not in names]:
            page = self.clearingPages.pop(name)
            stack.removeWidget(page)
            page.deleteLater()
        op = self.clearingOp
        if op is not None:
            self.form.clearingSelected.setText(
                translate("VCarveInlay", "Settings for %s") % op.ToolController.Label
            )
            page = self.clearingPages.get(op.Name)
            if page is None:
                page = _ClearingSettings(op, self.pageGetFields)
                self.clearingPages[op.Name] = page
                stack.addWidget(page)
            stack.setCurrentWidget(page)
        self.updateFormConditionalState(self.form)

    def _addClearing(self, obj, index):
        tc = self.form.clearingAdd.itemData(index)
        if tc is not None:
            self._keepClearing()
            obj.ClearingTools = obj.ClearingTools + [tc]
            added = [op for op in obj.Proxy.clearingOps(obj) if op.ToolController == tc]
            self._clearingRows(obj, added[0] if added else None)
            self.setDirty()

    def _editClearing(self, obj):
        """Show the selected clearing tool's controller on the Tool Controller tab."""
        op = self.clearingOp
        panel = getattr(obj.ViewObject.Proxy, "panel", None)
        pages = getattr(panel, "featurePages", [])
        page = next((p for p in pages if isinstance(p, TaskPanelToolControllerPage)), None)
        if op is None or page is None:
            return
        self._keepClearing()
        page.showClearing(obj, op)
        stack = page.form.parentWidget()
        tabs = stack.parentWidget() if stack is not None else None
        if isinstance(tabs, QtGui.QTabWidget):
            tabs.setCurrentWidget(page.form)

    def _removeClearing(self, obj):
        op = self.clearingOp
        if op is not None:
            obj.ClearingTools = [tc for tc in obj.ClearingTools if tc != op.ToolController]
            self.clearingOp = None
            self._clearingRows(obj)
            self.setDirty()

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
        if obj.FloorPattern != self.form.floorPattern.currentText():
            obj.FloorPattern = self.form.floorPattern.currentText()
        self._keepClearing()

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
        self.form.floorPattern.setCurrentText(obj.FloorPattern)
        self._clearingRows(obj)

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
        for op in obj.Proxy.clearingOps(obj):
            op.Proxy.deleting = True
            obj.Document.removeObject(op.Name)
        return super().onDelete(vobj, arg2)


class ClearingViewProvider(ViewProvider):
    def canDelete(self, obj):
        # its V-carve deletes it along with itself, so deleting the V-carve needs no asking
        return obj == self.vobj.Object.VCarve

    def setEdit(self, vobj=None, mode=0):
        obj = (vobj or self.vobj).Object
        vcarve = obj.VCarve
        if mode == 0 and vcarve is not None:
            vcarve.Proxy.openClearing = obj.Name
            view = vcarve.ViewObject
            QtCore.QTimer.singleShot(0, lambda: view.Document.setEdit(view, 0))
        return False

    def updateData(self, obj, prop):
        super().updateData(obj, prop)
        if prop != "VCarve" or obj.VCarve is not None or obj.Document.Restoring:
            return
        # its V-carve was deleted: go with it once that is done, unless an undo brought it back
        doc, name = obj.Document, obj.Name

        def remove():
            op = doc.getObject(name)
            if op is not None and op.VCarve is None:
                doc.removeObject(name)

        QtCore.QTimer.singleShot(0, remove)

    def onDelete(self, vobj, arg2=None):
        # deleting it takes its tool off its V-carve's Clearing tools; meanwhile the V-carve
        # leaves it be, for FreeCAD to delete. Only meanwhile: the delete can still be called off
        obj = vobj.Object
        vcarve = obj.VCarve
        obj.Proxy.deleting = True
        try:
            if vcarve is not None:
                tools = [tc for tc in vcarve.ClearingTools if tc != obj.ToolController]
                vcarve.ClearingTools = tools
        finally:
            obj.Proxy.deleting = False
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
