# -*- coding: utf-8 -*-
"""Trim the Options tab of the CAM post-processing dialog for machines using the NibblerBOT post.

Knox Makers members post with the settings in NibblerBOT.fcm. Of the machine's output options
they only see Enable Remote Posting; the post's own properties are already limited to the
ones it marks for the dialog (Default Remote User, the dust options, verbose logging). Hidden
widgets still hold the machine's values, so the output is unchanged. On the Overview tab the
Options and Post Processor Parameters groups are hidden too. For every machine, the Output
tab's Filename template shows the CAM preference's when the Job has none of its own.
"""

import json
import os

from PySide import QtWidgets

POST_NAMES = ("NibblerBOT", "NibblerBOTV2")
VISIBLE_MACHINE_OPTIONS = ("remote_post",)
HIDDEN_OVERVIEW_GROUPS = ("groupBoxOptions", "groupBoxPostParams")


def _uses_our_post(machine_path):
    if not machine_path:
        return False
    try:
        with open(machine_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    return data.get("postprocessor", {}).get("file_name") in POST_NAMES


def _trim_options(dialog):
    """Hide every machine output option except VISIBLE_MACHINE_OPTIONS."""
    post_widgets = [widget for widget, _entry in dialog._post_config_widgets.values()]
    shown = []
    for fields in dialog._machine_output_field_widgets.values():
        for name, widget in fields.items():
            if name in VISIBLE_MACHINE_OPTIONS:
                shown.append(widget)
            else:
                layout = widget.parentWidget().layout()
                if isinstance(layout, QtWidgets.QFormLayout):
                    layout.setRowVisible(widget, False)
                else:
                    widget.setVisible(False)

    for group in dialog._dynamic_output_groups:
        keep = any(group.isAncestorOf(w) for w in shown + post_widgets)
        group.setVisible(keep)


def install():
    """Wrap the dialog's machine rebuild, which runs on open and on each machine change."""
    try:
        from Path.Post.Gui.DlgPostProcess import PostProcessDialog
    except ImportError:
        return  # FreeCAD before 26.3 has no post-processing dialog
    if getattr(PostProcessDialog, "_km_trims_options", False):
        return

    rebuild = PostProcessDialog._rebuild_machine_output_section
    populate_output = PostProcessDialog._populate_output

    def rebuild_and_trim(self):
        rebuild(self)
        ours = _uses_our_post(self.dialog.comboBoxMachine.currentData())
        if ours:
            _trim_options(self)
        # Overview tab: the sanity report checkbox and Show Pre-processing Dialogs do nothing
        for group in HIDDEN_OVERVIEW_GROUPS:
            getattr(self.dialog, group).setVisible(not ours)

    def populate_output_with_default_template(self):
        # The box shows only the Job's own output file; Jobs made before the CAM preference
        # was set have none and post with the preference's (%d.ngc from install.py) instead
        populate_output(self)
        template = self.dialog.lineEditFilenameTemplate
        if not template.text().strip():
            from Path.Preferences import defaultOutputFile

            template.setText(os.path.basename(defaultOutputFile()))

    PostProcessDialog._rebuild_machine_output_section = rebuild_and_trim
    PostProcessDialog._populate_output = populate_output_with_default_template
    PostProcessDialog._km_trims_options = True
