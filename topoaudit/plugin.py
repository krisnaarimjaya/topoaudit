"""
plugin.py
QGIS Plugin controller for TopoAudit (toolbar, Vector menu, and DockWidget lifecycle).
"""

import os
from typing import Optional

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from .ui.dock_widget import TopoAuditDockWidget


class TopoAuditPlugin:
    """Main QGIS Plugin class registered via classFactory(iface)."""

    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.action: Optional[QAction] = None
        self.dock_widget: Optional[TopoAuditDockWidget] = None

    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, "icon.svg")
        icon = QIcon(icon_path) if os.path.exists(icon_path) else QIcon()

        self.action = QAction(icon, "TopoAudit — Spatial Audit & Topology QC", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip("Open TopoAudit Panel (Data Audit & Topology Validation)")
        self.action.triggered.connect(self.toggle_dock)

        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToVectorMenu("&TopoAudit", self.action)

    def unload(self):
        if self.dock_widget is not None:
            self.dock_widget.cleanup()
            self.iface.removeDockWidget(self.dock_widget)
            self.dock_widget.deleteLater()
            self.dock_widget = None

        if self.action is not None:
            self.iface.removePluginVectorMenu("&TopoAudit", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

    def toggle_dock(self, checked: bool):
        if self.dock_widget is None:
            self.dock_widget = TopoAuditDockWidget(self.iface, self.iface.mainWindow())
            self.dock_widget.visibilityChanged.connect(self._on_dock_visibility_changed)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_widget)

        if checked:
            self.dock_widget.show()
            self.dock_widget.raise_()
        else:
            self.dock_widget.hide()

    def _on_dock_visibility_changed(self, visible: bool):
        if self.action is not None and self.action.isChecked() != visible:
            self.action.blockSignals(True)
            self.action.setChecked(visible)
            self.action.blockSignals(False)
