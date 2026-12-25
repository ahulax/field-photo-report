# SPDX-License-Identifier: GPL-2.0-or-later
"""Menu entry, window, and the connection to the add-on."""

import os

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from . import constants


class FieldPhotoReportPlugin:

    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dialog = None
        self.addon = None
        self.addon_message = ''

    def initGui(self):  # noqa: N802 (name set by QGIS)
        icon = QIcon(os.path.join(os.path.dirname(__file__), 'icon.svg'))
        self.action = QAction(
            icon, constants.PLUGIN_NAME + '...', self.iface.mainWindow())
        self.action.setObjectName('fieldPhotoReportOpen')
        self.action.triggered.connect(self.open)
        self.iface.addPluginToMenu(constants.PLUGIN_NAME, self.action)
        self.iface.addToolBarIcon(self.action)
        # The add-on may have started first.
        from qgis.utils import plugins
        addon = plugins.get(constants.ADDON_ID)
        if addon is not None and hasattr(addon, 'connect_to'):
            addon.connect_to(self)

    def unload(self):
        if self.addon is not None and hasattr(self.addon, 'disconnected'):
            self.addon.disconnected()
        self.addon = None
        self._drop_dialog()
        self.iface.removePluginMenu(constants.PLUGIN_NAME, self.action)
        self.iface.removeToolBarIcon(self.action)
        self.action.deleteLater()
        self.action = None

    def open(self):
        if self.dialog is None:
            from .dialog import ReportDialog
            self.dialog = ReportDialog(
                self.iface, self.addon, self.addon_message,
                self.iface.mainWindow())
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def _drop_dialog(self):
        if self.dialog is not None:
            self.dialog.shut_down()
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None

    # ---------------------------------------------------------- add-on

    def register_addon(self, addon, api):
        """Called by the add-on. Returns False when versions do not fit."""
        fits = api == constants.ADDON_API
        self.addon = addon if fits else None
        self.addon_message = '' if fits else (
            'The Pro add-on and this plugin have versions that do not fit '
            'together. Update both.')
        self._drop_dialog()
        return fits

    def unregister_addon(self):
        self.addon = None
        self.addon_message = ''
        self._drop_dialog()
