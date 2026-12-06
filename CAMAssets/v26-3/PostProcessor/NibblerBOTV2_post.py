# SPDX-License-Identifier: LGPL-2.1-or-later

# ***************************************************************************
# *   Copyright (c) 2024 FreeCAD Developers                                 *
# *                                                                         *
# *   This file is part of the FreeCAD CAx development system.              *
# *                                                                         *
# *   This program is free software; you can redistribute it and/or modify  *
# *   it under the terms of the GNU Lesser General Public License (LGPL)    *
# *   as published by the Free Software Foundation; either version 2 of     *
# *   the License, or (at your option) any later version.                   *
# *   for detail see the LICENCE text file.                                 *
# *                                                                         *
# *   FreeCAD is distributed in the hope that it will be useful,            *
# *   but WITHOUT ANY WARRANTY; without even the implied warranty of        *
# *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the         *
# *   GNU Lesser General Public License for more details.                   *
# *                                                                         *
# *   You should have received a copy of the GNU Library General Public     *
# *   License along with FreeCAD; if not, write to the Free Software        *
# *   Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  *
# *   USA                                                                   *
# *                                                                         *
# ***************************************************************************

"""
NibblerBOT V2 Post Processor

A modern implementation of the NibblerBOT post processor using the new machine
configuration system and remote posting pattern.

Features:
- Extends LinuxCNC post processor
- Remote G-code upload via HTTPS API
- Dust collection control (M208/M209)
- GUI dialogs for username selection and file management
"""

# ============================================================================
# Imports
# ============================================================================

import os
import sys
import re
import importlib.util
from dataclasses import replace
from typing import Any, Dict

import Constants
import FreeCAD
import Path
import requests
from Path.Dressup.Utils import toolController
from Path.Post.Processor import SCOPE_JOB, SCOPE_MACHINE, property_scope

# Qt Imports - try multiple versions for compatibility
try:
    import PySide  # FreeCAD wrapper
except ImportError:
    try:
        import PySide6 as PySide  # Qt6
    except ImportError:
        import PySide2 as PySide  # Qt5

from PySide import QtCore, QtGui, QtWidgets

# ============================================================================
# Module Configuration
# ============================================================================

translate = FreeCAD.Qt.translate

# Logging configuration
if False:  # Set to True for debug logging
    Path.Log.setLevel(Path.Log.Level.DEBUG, Path.Log.thisModule())
    Path.Log.trackModule(Path.Log.thisModule())
else:
    Path.Log.setLevel(Path.Log.Level.INFO, Path.Log.thisModule())

# Global variables
selected_username = None  # Remember last selected username
DEFAULT_ENDPOINT = "nibblerbot.knoxmakers.org"
DEFAULT_PORT = 1337
REQUEST_TIMEOUT = 15  # seconds, for user and file listings
UPLOAD_TIMEOUT = 120  # seconds, for the G-code upload
DUST_ON = "M208"
DUST_OFF = "M209"
POST_TYPE = "machine"

# The only post properties members see on the post dialog's Options tab; every other one is
# set in the machine file. PostDialog.py hides the machine output options the same way.
DIALOG_PROPERTIES = (
    "remote_user",
    "dust_collection_start",
    "dust_collection_end",
    "enable_verbose_logging",
)


def default_remote_user(doc):
    """The Author name from Preferences, else the name saved on the document, without e-mail."""
    author = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Document").GetString(
        "prefAuthor", ""
    )
    if not author and doc:
        author = getattr(doc, "LastModifiedBy", "") or getattr(doc, "CreatedBy", "")
    return author.split("<")[0].strip()  # "John Doe <john@doe.com>" is allowed there


# ============================================================================
# Import Base LinuxCNC Post Processor
# ============================================================================

try:
    from Path.Post.scripts.linuxcnc_post import Linuxcnc

    Path.Log.debug("NibblerBOTV2: Successfully imported Linuxcnc via normal import")
except (ImportError, ModuleNotFoundError) as e:
    Path.Log.debug(f"NibblerBOTV2: Normal import failed: {e}, trying fallback")
    # Fallback for dynamic module loading
    try:
        if "__file__" in globals():
            script_dir = os.path.dirname(__file__)
        else:
            script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
            for path in Path.Preferences.searchPathsPost():
                test_path = os.path.join(path, "linuxcnc_post.py")
                if os.path.exists(test_path):
                    script_dir = path
                    break

        linuxcnc_path = os.path.join(script_dir, "linuxcnc_post.py")
        Path.Log.debug(f"NibblerBOTV2: Trying to load linuxcnc_post from: {linuxcnc_path}")

        spec = importlib.util.spec_from_file_location("linuxcnc_post", linuxcnc_path)
        if spec and spec.loader:
            linuxcnc_module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(linuxcnc_module)
            Linuxcnc = linuxcnc_module.Linuxcnc
            Path.Log.debug("NibblerBOTV2: Successfully loaded Linuxcnc via fallback")
        else:
            raise ImportError(f"Could not create spec for linuxcnc_post at {linuxcnc_path}")
    except Exception as fallback_error:
        Path.Log.error(f"NibblerBOTV2: Failed to load linuxcnc_post: {fallback_error}")
        raise


# ============================================================================
# API Communication Class
# ============================================================================


class NibblerBotAPI:
    """Handles all communication with the NibblerBOT REST API."""

    def __init__(self, endpoint=DEFAULT_ENDPOINT, port=DEFAULT_PORT):
        """Initialize API handler.

        Args:
            endpoint: Hostname or IP address, optionally with a scheme (https:// by default)
            port: Port number of the API
        """
        if "://" not in endpoint:
            endpoint = f"https://{endpoint}"
        self.base_url = f"{endpoint.rstrip('/')}:{port}/"

    def fetch_usernames(self):
        """Fetch list of usernames from NibblerBOT API.

        Returns:
            list: List of username strings, or empty list on error
        """
        url = f"{self.base_url}api/v1/users/list"
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if data.get("status") == 1:
                return data.get("data", [])
        except requests.RequestException as e:
            FreeCAD.Console.PrintError(f"Error fetching usernames: {e}\n")
        return []

    def fetch_files(self, username, path="/"):
        """Fetch file list for a specific user and path.

        Args:
            username: Username to fetch files for
            path: Remote path to list

        Returns:
            dict: Dictionary with 'dirs' and 'files' lists, or empty dict on error
        """
        url = f"{self.base_url}api/v1/files/list.php"
        data = {"user": username, "location": path}
        try:
            response = requests.post(url, data=data, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            result = response.json()
            if isinstance(result, dict) and "data" in result:
                return result["data"]
        except requests.RequestException as e:
            FreeCAD.Console.PrintError(f"Error fetching files: {e}\n")
        return {}

    def upload_file(self, username, file_content, filename, path):
        """Upload file to NibblerBOT API.

        Args:
            username: Username for upload
            file_content: G-code content as string
            filename: Name of file to create
            path: Remote path for upload

        Returns:
            requests.Response: Response object from upload request
        """
        url = f"{self.base_url}api/v1/plugins/upload"
        files = {"fileUpload": (filename, file_content, "text/plain")}
        data = {
            "user": username,
            "location": path,
            "uploader": "direct",
            "filename": filename,
            "config": "{}",
            "options": "{}",
        }
        return requests.post(url, files=files, data=data, timeout=UPLOAD_TIMEOUT)


# ============================================================================
# GUI Components Class
# ============================================================================


class NibblerBotGUI:
    """Handles all GUI interactions for NibblerBOT upload workflow."""

    def __init__(self, api=None):
        """Initialize GUI handler.

        Args:
            api: NibblerBotAPI instance (creates new one if not provided)
        """
        self.api = api or NibblerBotAPI()
        self.selected_username = None

    def prompt_username_selection(self, usernames):
        """Show dialog to select username from available list.

        Args:
            usernames: List of available usernames

        Returns:
            str: Selected username, or None if cancelled
        """
        dialog = QtWidgets.QDialog()
        dialog.setWindowTitle("Select Remote User Folder")
        layout = QtWidgets.QVBoxLayout(dialog)

        label = QtWidgets.QLabel("Please select your user folder:")
        layout.addWidget(label)

        # Username combo box with search
        combo_box = ComboBoxWithSearch()
        combo_box.addItem("")  # Blank entry
        combo_box.addItems(usernames)

        # Restore previously selected username if available
        if self.selected_username in usernames:
            combo_box.setCurrentText(self.selected_username)

        layout.addWidget(combo_box)

        # OK/Cancel buttons
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(dialog.accept)
        button_box.rejected.connect(dialog.reject)
        button_box.button(QtWidgets.QDialogButtonBox.Ok).setText("Select")
        layout.addWidget(button_box, alignment=QtCore.Qt.AlignHCenter)

        # Show dialog and get result
        if dialog.exec_():
            self.selected_username = combo_box.currentText()
        else:
            self.selected_username = None

        return self.selected_username

    def prompt_and_upload(self, file_content, filename, default_user=""):
        """Orchestrate the complete upload workflow with GUI dialogs.

        This is the main entry point for the upload process. It:
        1. Fetches available usernames from API
        2. Prompts user to select their username
        3. Shows file manager dialog for location selection
        4. Uploads the file to selected location

        Args:
            file_content: G-code content as string
            filename: Suggested filename
            default_user: Username picked first in the prompt when it is one of the users

        Returns:
            bool: True if upload successful, False otherwise
        """
        # Fetch available usernames
        usernames = self.api.fetch_usernames()
        if not usernames:
            FreeCAD.Console.PrintError("Error fetching usernames or no usernames available.\n")
            return False

        matches = [u for u in usernames if u.casefold() == default_user.strip().casefold()]
        if matches:
            self.selected_username = matches[0]
        username = self.prompt_username_selection(usernames)

        if not username:
            FreeCAD.Console.PrintWarning("No username provided. Upload cancelled.\n")
            return False

        # Clean up filename
        filename = os.path.basename(filename)
        if filename.endswith(".FCStd"):
            filename = filename.replace(".FCStd", ".ngc")

        FreeCAD.Console.PrintMessage(f"Uploading: {filename}\n")

        # Show file manager dialog for location selection
        dialog = FileManagerDialog(self.api, username, file_content, filename)
        if not dialog.exec_():
            return False

        # Get final path and filename from dialog
        selected_path = dialog.current_path
        selected_file_name = dialog.file_name_input.text()

        if not selected_file_name:
            FreeCAD.Console.PrintWarning("No file name provided. Upload cancelled.\n")
            return False

        # Perform upload
        try:
            response = self.api.upload_file(
                username, file_content, selected_file_name, selected_path
            )
            if response.status_code == 200:
                FreeCAD.Console.PrintMessage("Upload successful!\n")
                return True
            else:
                FreeCAD.Console.PrintError(
                    f"Upload failed! {response.status_code} {response.text}\n"
                )
                return False
        except Exception as e:
            FreeCAD.Console.PrintError(f"Upload error: {str(e)}\n")
            return False


# ============================================================================
# GUI Helper Widgets
# ============================================================================


class ComboBoxWithSearch(QtWidgets.QComboBox):
    """ComboBox with search/autocomplete functionality for easy username selection."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setEditable(True)
        self.setInsertPolicy(QtWidgets.QComboBox.NoInsert)

        # Setup completer for search-as-you-type
        self.completer = QtWidgets.QCompleter(self)
        self.setCompleter(self.completer)
        self.completer.setCompletionMode(QtWidgets.QCompleter.PopupCompletion)

        self.set_model(QtGui.QStandardItemModel())
        self.completer.setModel(self.model())

    def set_model(self, model):
        """Set the model for the combo box."""
        self.clear()
        self.setModel(model)

    def addItems(self, items):
        """Add items to the combo box."""
        for item in items:
            self.addItem(item)


class CustomSortModel(QtCore.QSortFilterProxyModel):
    """Custom sorting model for file list with folders-first sorting."""

    def __init__(self, sort_column=1, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sort_column = 1  # Default sort by date

    def sort(self, column, order=QtCore.Qt.AscendingOrder):
        """Override sort to track column."""
        self.sort_column = column
        super().sort(column, order)

    def lessThan(self, left, right):
        """Override comparison to implement folders-first sorting."""
        # Check if item is folder based on empty 'Date Modified' field
        left_date = self.sourceModel().data(left.sibling(left.row(), 1), QtCore.Qt.DisplayRole)
        right_date = self.sourceModel().data(right.sibling(right.row(), 1), QtCore.Qt.DisplayRole)

        left_is_folder = not left_date
        right_is_folder = not right_date

        # Folders always come before files
        if left_is_folder or right_is_folder:
            return False

        # Sort files by designated column
        if self.sort_column == 0:  # Name
            left_data = self.sourceModel().data(left.sibling(left.row(), 0), QtCore.Qt.DisplayRole)
            right_data = self.sourceModel().data(
                right.sibling(right.row(), 0), QtCore.Qt.DisplayRole
            )
        elif self.sort_column == 1:  # Date
            left_data = QtCore.QDateTime.fromString(left_date, "yyyy-MM-dd HH:mm:ss")
            right_data = QtCore.QDateTime.fromString(right_date, "yyyy-MM-dd HH:mm:ss")
        elif self.sort_column == 2:  # Size
            left_data = self._extract_size(
                self.sourceModel().data(left.sibling(left.row(), 2), QtCore.Qt.DisplayRole)
            )
            right_data = self._extract_size(
                self.sourceModel().data(right.sibling(right.row(), 2), QtCore.Qt.DisplayRole)
            )
        else:
            return False

        return left_data < right_data

    def _extract_size(self, size_str):
        """Convert size string with units (KB, MB, etc.) to numeric bytes."""
        if not size_str:
            return 0

        size_str = size_str.strip().upper()
        if "KB" in size_str:
            return float(size_str.replace("KB", "").strip()) * 1024
        elif "MB" in size_str:
            return float(size_str.replace("MB", "").strip()) * 1024 * 1024
        elif "GB" in size_str:
            return float(size_str.replace("GB", "").strip()) * 1024 * 1024 * 1024
        elif "TB" in size_str:
            return float(size_str.replace("TB", "").strip()) * 1024 * 1024 * 1024 * 1024
        elif "BYTES" in size_str:
            return float(size_str.replace("BYTES", "").strip())
        else:
            return float(size_str) if size_str else 0


# ============================================================================
# GUI Dialog Classes
# ============================================================================


class FileManagerDialog(QtWidgets.QDialog):
    """Dialog for browsing remote NibblerBOT file system and selecting upload location."""

    def __init__(self, api, username, file_content, filename):
        super().__init__()
        self.api = api
        self.username = username
        self.file_content = file_content
        self.filename = filename
        self.current_path = "/"

        self._setup_ui()
        self.refresh_file_list()

    def _setup_ui(self):
        """Initialize the user interface."""
        self.setWindowTitle("Select Directory and File Name")
        self.setLayout(QtWidgets.QVBoxLayout())

        # File browser tree view
        self.file_list = QtWidgets.QTreeView()
        self.file_list.setRootIsDecorated(False)
        self.file_list.setAlternatingRowColors(True)
        self.file_list.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.file_list.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.layout().addWidget(self.file_list)

        # Connect signals
        self.file_list.doubleClicked.connect(self._on_double_click)
        self.file_list.clicked.connect(self._on_single_click)

        # Setup model with custom sorting
        self.model = QtGui.QStandardItemModel()
        self.model.setHorizontalHeaderLabels(["Name", "Date Modified", "Size"])

        self.proxy_model = CustomSortModel()
        self.proxy_model.setSourceModel(self.model)
        self.file_list.setModel(self.proxy_model)

        # Set column widths
        self.file_list.setColumnWidth(0, 300)  # Name
        self.file_list.setColumnWidth(1, 150)  # Date
        self.file_list.setColumnWidth(2, 100)  # Size

        # Enable sorting (default: most recent first)
        self.file_list.setSortingEnabled(True)
        self.file_list.sortByColumn(1, QtCore.Qt.DescendingOrder)

        # File name input
        self.file_name_input = QtWidgets.QLineEdit(self.filename)
        self.layout().addWidget(QtWidgets.QLabel("File Name:"))
        self.layout().addWidget(self.file_name_input)

        # OK/Cancel buttons
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(self._on_save)
        button_box.rejected.connect(self.reject)
        self.layout().addWidget(button_box)

        self.resize(650, 400)

    def _fetch_files(self):
        """Fetch files from API."""
        return self.api.fetch_files(self.username, self.current_path)

    def refresh_file_list(self):
        """Refresh the file list display with current directory contents."""
        self.model.removeRows(0, self.model.rowCount())

        data = self._fetch_files()
        if not isinstance(data, dict):
            QtWidgets.QMessageBox.critical(self, "Error", "Invalid data format received from API.")
            return

        dirs = data.get("dirs", [])
        files = data.get("files", [])

        folder_icon = self.style().standardIcon(QtWidgets.QStyle.SP_DirIcon)
        file_icon = self.style().standardIcon(QtWidgets.QStyle.SP_FileIcon)

        # Add "Navigate Up" (..) entry if not at root
        if self.current_path != "/":
            navigate_up_item = QtGui.QStandardItem(folder_icon, "..")
            navigate_up_item.setEditable(False)
            self.model.appendRow(
                [navigate_up_item, QtGui.QStandardItem(""), QtGui.QStandardItem("")]
            )

        # Add directories (sorted alphabetically)
        dirs.sort(key=str.lower)
        for directory in dirs:
            folder_item = QtGui.QStandardItem(folder_icon, directory)
            folder_item.setEditable(False)
            self.model.appendRow([folder_item, QtGui.QStandardItem(""), QtGui.QStandardItem("")])

        # Add files with metadata
        for file in files:
            name = file.get("name", "Unknown")
            date = file.get("date", "")
            time = file.get("time", "")
            date_modified = f"{date} {time}".strip()

            file_item = QtGui.QStandardItem(file_icon, name)
            file_item.setEditable(False)
            date_item = QtGui.QStandardItem(date_modified)

            # Format size string
            size_str = file.get("size", "")
            size_str = re.sub(r"(\d)([a-zA-Z])", r"\1 \2", size_str.strip())
            size_str = re.sub(r"\bB\b", "bytes", size_str)
            size_item = QtGui.QStandardItem(size_str)

            self.model.appendRow([file_item, date_item, size_item])

        self.file_list.clearSelection()
        self.file_name_input.setFocus()

    def _on_double_click(self, index):
        """Handle double-click: navigate directories or confirm file selection."""
        source_index = self.proxy_model.mapToSource(index)
        row = source_index.row()
        item = self.model.item(row, 0)
        if not item:
            return

        item_name = item.text()

        if item_name == "..":
            # Navigate up
            if self.current_path != "/":
                self.current_path = os.path.dirname(self.current_path.rstrip("/"))
                if not self.current_path:
                    self.current_path = "/"
                self.refresh_file_list()
        else:
            # Check if folder (no date modified) or file
            is_folder = not self.model.item(row, 1).text()
            if is_folder:
                # Navigate into folder
                self.current_path = os.path.join(self.current_path, item_name).replace("\\", "/")
                self.refresh_file_list()
            else:
                # Select file and save
                self.file_name_input.setText(item_name)
                self._on_save()

    def _on_single_click(self, index):
        """Handle single-click: populate filename field for files."""
        source_index = self.proxy_model.mapToSource(index)
        row = source_index.row()
        item = self.model.item(row, 0)
        if not item:
            return

        item_name = item.text()
        is_folder = not self.model.item(row, 1).text()

        if not is_folder and item_name != "..":
            self.file_name_input.setText(item_name)
            self.file_name_input.setFocus()

    def _on_save(self):
        """Handle save button: check for overwrite and accept dialog."""
        # Get list of existing files in current directory
        root_node = self.model.invisibleRootItem()
        existing_files = []
        for i in range(root_node.rowCount()):
            file_item = root_node.child(i, 0)
            if file_item:
                existing_files.append(file_item.text())

        # Check for overwrite
        input_file_name = self.file_name_input.text()
        if input_file_name in existing_files:
            self._prompt_overwrite()
        else:
            self.accept()

    def _prompt_overwrite(self):
        """Prompt user for file overwrite confirmation."""
        response = QtWidgets.QMessageBox.question(
            self,
            "Overwrite File",
            "File already exists. Do you want to overwrite it?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if response == QtWidgets.QMessageBox.Yes:
            self.accept()


# ============================================================================
# Dialog Classes
# ============================================================================


class DustCollectionOptionsDialog(QtWidgets.QDialog):
    def __init__(self, dust_on=True, dust_off=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dust Collection Options")
        self.setLayout(QtWidgets.QVBoxLayout())

        self.start_checkbox = QtWidgets.QCheckBox("Turn Dust Collection ON at Start (M208)")
        self.start_checkbox.setChecked(dust_on)
        self.layout().addWidget(self.start_checkbox)

        self.end_checkbox = QtWidgets.QCheckBox("Turn Dust Collection OFF at End (M209)")
        self.end_checkbox.setChecked(dust_off)
        self.layout().addWidget(self.end_checkbox)

        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        self.layout().addWidget(button_box)

    def get_options(self):
        return self.start_checkbox.isChecked(), self.end_checkbox.isChecked()


# ============================================================================
# NibblerBOT V2 Post Processor Class
# ============================================================================


class NibblerBOTV2(Linuxcnc):
    """
    NibblerBOT V2 post processor extending LinuxCNC.

    Features:
    - Remote G-code posting via HTTPS API
    - Dust collection control (M208/M209)
    - Interactive GUI dialogs for configuration
    - CAM validation checks

    Inherits all LinuxCNC functionality:
    - Tool length offset control (G43)
    - Path blending modes (G61/G61.1/G64)
    - Tool radius compensation
    """

    @classmethod
    def get_common_property_schema(cls):
        """NibblerBOT defaults: buzzer before the program end, spindle stop before M6."""
        common_props = super().get_common_property_schema()
        for prop in common_props:
            if prop["name"] == "postamble":
                prop["default"] = "M05\nG17 G54 G90 G80 G40\nM300\nM2"
            elif prop["name"] == "pre_tool_change":
                prop["default"] = "M5"
        return common_props

    @classmethod
    def get_property_schema(cls):
        """Return configuration schema for NibblerBOT-specific properties.

        Only DIALOG_PROPERTIES are offered on the post dialog; the rest, blending included,
        are machine settings.
        """
        linuxcnc_props = super().get_property_schema()

        nibblerbot_props = [
            {
                "name": "remote_endpoint",
                "type": "string",
                "label": translate("CAM", "Remote Endpoint"),
                "default": DEFAULT_ENDPOINT,
                "help": translate(
                    "CAM",
                    "Remote endpoint for posting G-code files. Can be IP address or hostname.",
                ),
            },
            {
                "name": "remote_port",
                "type": "int",
                "label": translate("CAM", "Remote Port"),
                "default": DEFAULT_PORT,
                "min": 1,
                "max": 65535,
                "help": translate("CAM", "Port number for remote posting endpoint."),
            },
            {
                "name": "remote_user",
                "type": "string",
                "label": translate("CAM", "Default Remote User"),
                "default": "",
                "help": translate(
                    "CAM",
                    "NibblerBOT user picked first when uploading; another one can be chosen "
                    "there. Filled in from the Author name in Preferences.",
                ),
            },
            {
                "name": "dust_collection_start",
                "type": "bool",
                "label": translate("CAM", "Dust Collection ON at Start"),
                "default": True,
                "help": translate("CAM", "Turn the dust collector on (M208) before cutting."),
            },
            {
                "name": "dust_collection_end",
                "type": "bool",
                "label": translate("CAM", "Dust Collection OFF at End"),
                "default": False,
                "help": translate("CAM", "Turn the dust collector off (M209) when the job ends."),
            },
            {
                "name": "enable_verbose_logging",
                "type": "bool",
                "label": translate("CAM", "Enable Verbose Logging"),
                "default": False,
                "help": translate("CAM", "Enable detailed logging for remote posting operations."),
            },
        ]

        props = linuxcnc_props + nibblerbot_props
        for prop in props:
            if property_scope(prop) == SCOPE_JOB and prop["name"] not in DIALOG_PROPERTIES:
                prop["scope"] = SCOPE_MACHINE
        return props

    def build_configuration_bundle(self, overrides=None):
        """Fill in the Default Remote User when nobody has typed one."""
        bundle = super().build_configuration_bundle(overrides)
        if not bundle.get("remote_user"):
            bundle["remote_user"] = default_remote_user(getattr(self._job, "Document", None))
        return bundle

    def __init__(
        self,
        job,
        tooltip=translate("CAM", "NibblerBOT V2 post processor"),
        tooltipargs=None,
        units="Metric",
    ) -> None:
        """Initialize NibblerBOT V2 post processor."""
        # From the dust options, then the dust popup; apply_configuration_bundle sets them
        self._dust_on = True
        self._dust_off = False
        self._dust_answered = False
        super().__init__(job=job, tooltip=tooltip, tooltipargs=tooltipargs, units=units)
        Path.Log.debug("NibblerBOT V2 post processor initialized.")

    def apply_configuration_bundle(self, overrides=None):
        """Add the dust collection M-codes to the preamble and postamble.

        Done here rather than on the finished G-code so the uploaded file gets them too,
        and so M209 lands before the program end instead of after it.
        """
        super().apply_configuration_bundle(overrides)
        if not self._dust_answered:
            self._dust_on = bool(self.values.get("DUST_COLLECTION_START", True))
            self._dust_off = bool(self.values.get("DUST_COLLECTION_END", False))
        self._plain_preamble = self.values.get("PREAMBLE") or ""
        self._plain_postamble = self.values.get("POSTAMBLE") or ""
        self._add_dust_codes()

    def _add_dust_codes(self):
        """Rebuild the preamble and postamble from the machine's, with the dust choice.

        The post-processing dialog applies the configuration before the popup is answered,
        so this runs again once it is.
        """
        preamble = self._plain_preamble
        if self._dust_on and DUST_ON not in preamble:
            # Trailing newline so LinuxCNC puts its blend command on a line of its own
            preamble = f"{preamble.rstrip()}\n{DUST_ON}\n".lstrip()
        self.values["PREAMBLE"] = preamble

        postamble = self._plain_postamble
        if self._dust_off and DUST_OFF not in postamble:
            lines = postamble.splitlines()
            # Before the buzzer or the program end; nothing after M2/M30 runs
            end = next(
                (
                    i
                    for i, line in enumerate(lines)
                    if line.split()[:1] in (["M300"], ["M2"], ["M30"])
                ),
                len(lines),
            )
            lines.insert(end, DUST_OFF)
            postamble = "\n".join(lines)
        self.values["POSTAMBLE"] = postamble

    def pre_processing_dialog(self):
        """Show pre-processing dialog for dust collection configuration.

        Returns:
            bool: True to continue post-processing, False to cancel
        """
        # Perform basic CAM validation; cancel if issues found
        if not self._validate_cam_setup():
            return False

        # Asked every time, like the old post, starting from the dust options
        try:
            if QtWidgets.QApplication.instance() is None:
                return True  # No GUI available, proceed with the dust options

            if getattr(self, "_bundle_applied", False):
                dust_on, dust_off = self._dust_on, self._dust_off
            else:  # the options are applied after this popup outside the post dialog
                bundle = self.build_configuration_bundle()
                dust_on = bool(bundle.get("dust_collection_start", True))
                dust_off = bool(bundle.get("dust_collection_end", False))
            options_dialog = DustCollectionOptionsDialog(dust_on, dust_off)
            if options_dialog.exec_() != QtWidgets.QDialog.Accepted:
                Path.Log.info("Dust collection dialog cancelled")
                return False
            self._dust_on, self._dust_off = options_dialog.get_options()
            self._dust_answered = True
            if getattr(self, "_bundle_applied", False):
                self._add_dust_codes()
            return True

        except (ImportError, Exception) as e:
            Path.Log.debug(f"GUI not available or error: {e}")
            return True  # Continue with defaults

    def remote_post(self, gcode_sections):
        """Override remote_post to handle NibblerBOT upload workflow."""
        # Check if remote posting is enabled
        if not self._machine or not hasattr(self._machine, "postprocessor_properties"):
            return

        if not self.values.get("REMOTE_POST"):
            Path.Log.debug("Remote posting is disabled")
            return

        props = self._machine.postprocessor_properties

        # Get configuration
        remote_endpoint = props.get("remote_endpoint") or DEFAULT_ENDPOINT
        remote_port = props.get("remote_port") or DEFAULT_PORT
        remote_user = props.get("remote_user", "")
        verbose = props.get("enable_verbose_logging", False)

        # Combine all G-code sections
        gcode = ""
        for section_name, section_gcode in gcode_sections:
            if section_gcode:
                gcode += section_gcode

        # Get filename
        filename = self._job.PostProcessorOutputFile
        if not filename or filename == "-":
            filename = "output.nc"

        # Send to NibblerBOT
        self._send_to_nibblerbot(
            remote_endpoint, remote_port, gcode, filename, remote_user, verbose
        )

    def _validate_cam_setup(self):
        """Perform basic validation of CAM setup.

        Returns:
            bool: True to continue post-processing, False to cancel
        """
        try:
            missing_feed_speeds = []

            used_tcs = {}
            for op in self._operations:
                tc = toolController(op)
                if tc is not None and getattr(op, "Active", True):
                    used_tcs[tc.Name] = tc

            if used_tcs:
                for TC in used_tcs.values():
                    entry = None
                    if hasattr(TC, "VertFeed") and TC.VertFeed.Value == 0.0:
                        entry = entry or {"Name": TC.Label}
                        entry["VertFeed"] = 0
                    if hasattr(TC, "HorizFeed") and TC.HorizFeed.Value == 0.0:
                        entry = entry or {"Name": TC.Label}
                        entry["HorizFeed"] = 0
                    if hasattr(TC, "SpindleSpeed") and TC.SpindleSpeed == 0.0:
                        entry = entry or {"Name": TC.Label}
                        entry["SpindleSpeed"] = 0
                    if entry:
                        missing_feed_speeds.append(entry)

            if missing_feed_speeds:
                app = QtWidgets.QApplication.instance()
                if app is not None:
                    dialog = QtWidgets.QDialog()
                    dialog.setWindowTitle("Missing Feed/Speeds")
                    dialog.resize(400, 300)
                    layout = QtWidgets.QVBoxLayout(dialog)

                    label = QtWidgets.QLabel(
                        "The following Tool Controllers have missing feeds/speed:"
                    )
                    layout.addWidget(label)

                    text_edit = QtWidgets.QTextEdit()
                    text_edit.setReadOnly(True)
                    for tc in missing_feed_speeds:
                        text_edit.append(f"{tc['Name']}")
                        if tc.get("VertFeed") == 0:
                            text_edit.append("  Missing: Vertical Feed")
                        if tc.get("HorizFeed") == 0:
                            text_edit.append("  Missing: Horizontal Feed")
                        if tc.get("SpindleSpeed") == 0:
                            text_edit.append("  Missing: Spindle Speed")
                    layout.addWidget(text_edit)

                    button_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok)
                    button_box.accepted.connect(dialog.accept)
                    layout.addWidget(button_box)

                    dialog.exec_()
                return False

            return True

        except Exception as e:
            Path.Log.error(f"Error during CAM validation: {str(e)}")
            return True

    def _send_to_nibblerbot(self, ip, port, gcode, fname, remote_user="", verbose=False):
        """Execute the upload workflow to send G-code to NibblerBOT.

        Args:
            ip: IP/hostname of the NibblerBOT API
            port: Port number of the NibblerBOT API
            gcode: G-code content as string
            fname: Filename to use
            remote_user: Username picked first in the user prompt
            verbose: Enable verbose logging
        """
        # Derive filename - prioritize FreeCAD document name
        if FreeCAD.ActiveDocument and FreeCAD.ActiveDocument.FileName:
            doc_filename = os.path.basename(FreeCAD.ActiveDocument.FileName)
            if doc_filename.endswith(".FCStd"):
                fname = doc_filename.replace(".FCStd", ".ngc")
            else:
                fname = os.path.splitext(doc_filename)[0] + ".ngc"
        else:
            # Fall back to provided filename
            fname = os.path.basename(fname)
            if not fname.endswith((".ngc", ".nc")):
                fname += ".ngc"

        FreeCAD.Console.PrintMessage(f"Preparing to send to NibblerBOT: {fname}\n")

        if verbose:
            Path.Log.info(f"Starting NibblerBOT upload workflow for: {fname}")
            if remote_user:
                Path.Log.info(f"Default remote user: {remote_user}")

        # Execute GUI upload workflow
        try:
            api = NibblerBotAPI(ip, port)
            gui = NibblerBotGUI(api)
            success = gui.prompt_and_upload(gcode, fname, remote_user)

            if success:
                FreeCAD.Console.PrintMessage(f"Successfully uploaded {fname} to NibblerBOT\n")
                if verbose:
                    Path.Log.info("Upload completed successfully")
            else:
                FreeCAD.Console.PrintWarning(f"Upload of {fname} was cancelled or failed\n")
                if verbose:
                    Path.Log.warning("Upload was not completed")

        except Exception as e:
            error_msg = f"Error during NibblerBOT upload: {str(e)}"
            FreeCAD.Console.PrintError(error_msg + "\n")
            Path.Log.error(error_msg)
            if verbose:
                import traceback

                Path.Log.error(f"Traceback: {traceback.format_exc()}")

    @property
    def tooltip(self):
        """Return tooltip description for this post processor."""
        return """
        NibblerBOT V2 Post Processor

        Generates G-code for NibblerBOT CNC machine (LinuxCNC-based).

        Features:
        - Tool length offset control (G43)
        - Remote posting to nibblerbot.knoxmakers.org
        - Dust collection control (M208/M209)
        - Interactive configuration dialogs
        - CAM validation checks
        """


# ============================================================================
# XY Before Z After Tool Change (FreeCAD 26.3 and 27.1 only)
# ============================================================================
# 26.3 only splits a first move that has both XY and Z, but every operation starts with a
# Z rapid on its own, so after a tool change the tool went down at the tool changer before
# moving away. This is the core fix (FreeCAD issue #33635), used on 26.3 and 27.1 until it
# is merged; NibblerBOT.fcm turns it on (its tool change ends at machine Z0). Other versions
# keep their own code.

_CODE_WORD = re.compile(r"([GMT])\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_BLOCK_WORD = re.compile(r"([A-Z])\s*([-+]?(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)
_BLOCK_COMMENT = re.compile(r"\([^)]*\)|;[^\n]*")
# A retract to the top of Z travel in machine coordinates, as in G53 G0 Z0
_BLOCK_RETRACT = re.compile(
    r"^\s*(?:N\d+\s*)?(?:G0*0\s*)?G53\s*(?:G0*0\s*)?Z\s*\+?(?:0+\.?0*|\.0+)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def _code(name):
    """A G or M code in one spelling: G00 and G0 both give G0. A tool
    selection such as T6 gives T."""
    match = _CODE_WORD.fullmatch(name.strip())
    if not match:
        return name.upper()
    if match[1].upper() == "T":
        return Constants.GCODE_BARE_T[0]
    return f"{match[1].upper()}{float(match[2]):g}"


def _block_codes(text):
    """The G and M codes and T words of a text block, and whether it holds nothing
    else that could move the machine down or sideways: no axis word, expression,
    call or unknown word. A line that retracts to machine Z0 (G53 G0 Z0) is let
    through."""
    text = _BLOCK_RETRACT.sub("", _BLOCK_COMMENT.sub(" ", text))
    codes = []
    only_codes = not _BLOCK_WORD.sub("", text).strip()
    for letter, value in _BLOCK_WORD.findall(text):
        letter = letter.upper()
        if letter in ("G", "M", "T"):
            codes.append(f"{letter}{float(value):g}")
        elif letter not in ("S", "F", "H", "D", "P", "N"):
            only_codes = False
    return codes, only_codes


# XY before Z after a tool change moves held Z rapids past these and nothing else:
# they do not move the machine nor change where a Z rapid goes (T is a tool prep).
# G90 is among them because nothing is held under G91.
_XY_BEFORE_Z_CROSS = {
    _code(name)
    for name in Constants.GCODE_DWELL
    + Constants.GCODE_PLANE
    + Constants.GCODE_CYCLE_CANCEL
    + Constants.GCODE_ABSOLUTE
    + Constants.GCODE_FEED_UNITS_PER_MIN
    + Constants.GCODE_RETURN_MODE
    + Constants.MCODE_SPINDLE_ON
    + Constants.MCODE_COOLANT_ON
    + Constants.GCODE_BARE_T
}

# Before a Z rapid is held, these may also come between the tool change and the
# operation's first move: they change modes but do not move the machine.
_XY_BEFORE_Z_PASS = _XY_BEFORE_Z_CROSS | {
    _code(name)
    for name in Constants.GCODE_UNITS
    + Constants.GCODE_FIXTURES
    + ["G54.1", "G40"]
    + Constants.GCODE_TOOL_LENGTH_OFFSET
    + Constants.MCODE_SPINDLE_OFF
    + Constants.MCODE_COOLANT_OFF
}


def _block_passes(text, allowed=_XY_BEFORE_Z_PASS):
    """Whether a text block holds only comments and allowed codes."""
    codes, only_codes = _block_codes(text or "")
    return only_codes and {_code(code) for code in codes} <= allowed


def _blocks_after(texts, allowed=_XY_BEFORE_Z_PASS):
    """Whether the text blocks all hold only comments and allowed codes, and
    the distance mode, G90 or G91, that they leave set, or None."""
    mode = None
    for text in texts:
        for code in _block_codes(text or "")[0]:
            if code in ("G90", "G91"):
                mode = code
    return all(_block_passes(text, allowed) for text in texts), mode


def _expand_xy_before_z(self, postables):
    """Move to XY before Z after a tool change.

    When machine processing.xy_before_z_after_tool_change is True, the
    tool change is taken to leave the tool at a safe height, so the Z
    rapids after it are moves down. They are held back until the first XY
    rapid, which goes first. A rapid with Z and other axes is split: the
    rest goes where it is, the Z part is held. Rotary axes move at the
    safe height, with the XY rapid or on their own.

    Wherever that is not certain, the order is kept: the held Z rapids go
    out where they were and nothing more is moved until the next tool
    change. That happens at
    - a Z rapid that goes up from the one held before it,
    - a feed move, a probe or any other move that is not a rapid,
    - a command not in _XY_BEFORE_Z_CROSS once a Z rapid is held (G91,
      G43, a fixture, ...), or not in _XY_BEFORE_Z_PASS before that
      (G28, G53, M0, ...),
    - a text block with anything in it but comments, a retract to machine
      Z0 (G53 G0 Z0) and the codes of _XY_BEFORE_Z_PASS, including the
      blocks the post adds later: post tool change and the tool length
      offset after each M6, tool return, post fixture and post
      operation, and pre/post rotary around each rapid with A, B or C
      (to _XY_BEFORE_Z_CROSS when a held Z would cross them),
    - a rapid with W, which runs along Z, or any rapid under G91.
    A warning names the text blocks that keep the order.
    An M6 for the tool already selected, a tool controller that only
    changes the spindle, and the NO_TOOL_CHANGE format are not tool
    changes; the first M6 of each output file is one. 26.3 and 27.1 run it after
    _expand_translate_rapids, so it does nothing if the machine translates rapids.
    """
    if (
        not self.values["XY_BEFORE_Z_AFTER_TOOL_CHANGE"]
        or self._tool_change_format() == Constants.ToolChangeFormat.NO_TOOL_CHANGE
    ):
        return

    Path.Log.debug("Processing XY before Z after tool change")

    # What the post adds later: after each M6 (the post tool change block
    # and the tool length offset, as _expand_tool_change puts them), after
    # a tool controller, fixture or operation, and around each rapid with
    # A, B or C
    def after_m6(item, m6):
        texts = [self.values.get("POST_TOOL_CHANGE")]
        if self.values.get("OUTPUT_TOOL_LENGTH_OFFSET") and "T" in m6.Parameters:
            texts += [
                cmd.Annotations.get(Constants.ANNOT_AS_IS) or cmd.toGCode()
                for cmd in self._expand_tool_length_offset_post_command(item, m6)
            ]
        return texts

    after_item = {
        "tool_controller": [self.values.get("TOOL_RETURN")],
        "fixture": [self.values.get("POST_FIXTURE_CHANGE")],
        "operation": [self.values.get("POST_OPERATION")],
    }
    rotary_blocks = [self.values.get("PRE_ROTARY_MOVE"), self.values.get("POST_ROTARY_MOVE")]
    rotary_blocks_pass, rotary_mode = _blocks_after(rotary_blocks)
    rotary_blocks_cross = _blocks_after(rotary_blocks, _XY_BEFORE_Z_CROSS)[0]
    # What goes with the XY part of a split rapid; W runs along Z
    level = ("X", "Y", "U", "V", "A", "B", "C")
    warned = set()

    def warn(text):
        # Once for each set of codes: a work plane block, say, differs only in its numbers
        codes = tuple(_block_codes(text)[0])
        if codes not in warned:
            warned.add(codes)
            text = " ".join(text.split())
            Path.Log.warning(
                f"XY Before Z After Tool Change: order kept, the post writes '{text}'"
                " before the first XY move"
            )

    def text_block(text):
        """Follow the modes and tools a text block of the post sets, and keep
        the order from a block that does not pass."""
        nonlocal incremental, tool, prepped, tool_change_seen
        for code in _block_codes(text or "")[0]:
            if code in ("G90", "G91"):
                incremental = code == "G91"
            elif code == "M6":
                tool = prepped = None
            elif code.startswith("T"):
                prepped = float(code[1:])
        if tool_change_seen and not _block_passes(text):
            tool_change_seen = False
            warn(text)

    def tool_change(number):
        nonlocal tool, prepped
        new = number is None or number != tool
        tool = prepped = number
        return new

    # A section is a file of its own when the output is split
    for section_name, sublist in postables:
        tool = None
        prepped = None
        incremental = False
        tool_change_seen = False

        # An operation under several fixtures is one Postable, listed once for each:
        # a changed path goes on a new Postable at this place in the list only
        for index, item in enumerate(sublist):
            if item.item_type == "str":
                text_block(item.data.get("str", ""))

            elif item.path:
                commands = item.path.Commands
                new_commands = []
                held_z = []

                for cmd in commands:
                    if cmd.Name in Constants.GCODE_DISTANCE_MODE:
                        incremental = cmd.Name in Constants.GCODE_INCREMENTAL
                    elif cmd.Name.startswith(Constants.GCODE_BARE_T[0]):
                        word = _CODE_WORD.fullmatch(cmd.Name)
                        prepped = float(word[2]) if word else None
                    if rotary_mode and cmd.Parameters.keys() & {"A", "B", "C"}:
                        incremental = rotary_mode == "G91"

                    if cmd.Name.startswith("("):
                        pass

                    elif cmd.Name in Constants.MCODE_TOOL_CHANGE:
                        holding = bool(held_z)
                        new_commands.extend(held_z)
                        held_z = []
                        if tool_change(cmd.Parameters.get("T", prepped)):
                            tool_change_seen = True
                        elif holding:
                            tool_change_seen = False
                        for text in after_m6(item, cmd):
                            text_block(text)

                    elif not tool_change_seen:
                        pass

                    elif cmd.Name in Constants.GCODE_MOVE_RAPID:
                        params = cmd.Parameters
                        z = params.get("Z")
                        rotary_ok = not params.keys() & {"A", "B", "C"} or (
                            rotary_blocks_cross if held_z or z is not None else rotary_blocks_pass
                        )
                        if (
                            not incremental
                            and "W" not in params
                            and (z is None or not held_z or z <= held_z[-1].Parameters["Z"])
                            and rotary_ok
                        ):
                            if z is not None:
                                rest = {k: v for k, v in params.items() if k != "Z"}
                                if rest.keys() & set(level):
                                    new_commands.append(
                                        Path.Command(cmd.Name, rest, cmd.Annotations)
                                    )
                                    z_params = {k: v for k, v in params.items() if k not in level}
                                    cmd = Path.Command(cmd.Name, z_params, cmd.Annotations)
                                held_z.append(cmd)
                            else:
                                new_commands.append(cmd)
                            if "X" in params or "Y" in params:
                                new_commands.extend(held_z)
                                held_z = []
                                tool_change_seen = False
                            continue

                        if not rotary_ok:
                            warn(" ".join(text for text in rotary_blocks if text))
                        new_commands.extend(held_z)
                        held_z = []
                        tool_change_seen = False

                    elif _code(cmd.Name) in (
                        _XY_BEFORE_Z_CROSS if held_z else _XY_BEFORE_Z_PASS
                    ) and not (cmd.Parameters.keys() & {*level, "Z", "W"}):
                        pass

                    else:
                        new_commands.extend(held_z)
                        held_z = []
                        tool_change_seen = False

                    new_commands.append(cmd)

                if held_z:
                    new_commands.extend(held_z)
                    tool_change_seen = False

                if len(new_commands) != len(commands) or any(
                    new is not old for new, old in zip(new_commands, commands)
                ):
                    sublist[index] = replace(item, path=Path.Path(new_commands))
                    Path.Log.debug(f"Updated path for {item.label}")

            for text in after_item.get(item.item_type, []):
                text_block(text)


if tuple(FreeCAD.Version()[:2]) in (("26", "3"), ("27", "1")):
    NibblerBOTV2._expand_xy_before_z = _expand_xy_before_z


# ============================================================================
# Factory Functions
# ============================================================================

# FreeCAD looks for the class named postname.title(): "NibblerBOT" -> "Nibblerbot"
Nibblerbotv2 = NibblerBOTV2


def Create(job, *args):
    """Factory function for creating post processor instances."""
    return NibblerBOTV2(job, None, None, None, *args)


# ============================================================================
# Module Entry Point
# ============================================================================

if __name__ == "__main__":
    print("NibblerBOT V2 post processor module loaded successfully")
