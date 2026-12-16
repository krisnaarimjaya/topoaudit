"""
ui/dock_widget.py
Main dockable QGIS Plugin UI for TopoAudit (Tab 1: Spatial Data Audit, Tab 2: Topology Validation).
Supports Active QGIS Project layers + multi-format File/Folder sources (.gdb, .gpkg, .shp, .geojson),
live Map Canvas error preview, click-to-zoom/flash, error filtering, and Excel/CSV/GPKG exports.
"""

import os
import time
from datetime import datetime
from typing import Dict, List, Optional

from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.core import QgsProject, QgsVectorLayer

from ..core.audit_engine import _list_sublayers, audit_sources
from ..core.data_source import (
    QGIS_PROJECT_SOURCE_ID,
    DataSourceItem,
    discover_sources,
    get_active_qgis_vector_layers,
    open_vector_layer,
)
from ..core.logger import get_log_file_path, log_info
from ..core.models import AuditRecord, TopologyError, TopologyRule
from ..core.schema_validator import (
    SchemaValidationIssue,
    build_schema_template_from_records,
    load_schema_template,
    save_schema_template,
    validate_schema_by_source,
)
from ..exporters.report_exporter import (
    HAS_OPENPYXL,
    export_audit_csv,
    export_audit_excel,
    export_topology_csv,
    export_topology_excel,
)
from ..exporters.spatial_exporter import export_errors_to_geopackage
from ..topology import RuleRegistry, load_rules_from_json, save_rules_to_json
from ..topology.fixer import apply_fixes, get_available_fixes, resolve_project_layer
from ..topology.runner import run_topology_validation
from .dialogs import AddRuleDialog, EditRuleDialog, FieldDetailDialog
from .map_preview import MapPreviewManager
from .schema_dialog import SchemaReportDialog, TemplateLayerMappingDialog
from .theme import get_theme_palette, is_dark_theme


class NumericItem(QtWidgets.QTableWidgetItem):
    """Table item that sorts numerically rather than lexicographically."""

    def __init__(self, value):
        super().__init__(str(value))
        self.setData(QtCore.Qt.DisplayRole, value)

    def __lt__(self, other):
        try:
            return float(self.data(QtCore.Qt.DisplayRole)) < float(other.data(QtCore.Qt.DisplayRole))
        except (ValueError, TypeError):
            return super().__lt__(other)


class AuditWorker(QtCore.QThread):
    progress = QtCore.pyqtSignal(int, int, str)
    record_found = QtCore.pyqtSignal(object)
    finished = QtCore.pyqtSignal(list, dict)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, sources: List[DataSourceItem]):
        super().__init__()
        self.sources = sources
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            records, stats = audit_sources(
                self.sources,
                on_record=lambda r: self.record_found.emit(r),
                on_progress=lambda c, t, m: self.progress.emit(c, t, m),
                cancel_check=lambda: self._cancelled,
            )
            self.finished.emit(records, stats)
        except Exception as exc:
            self.failed.emit(str(exc))


class TopologyWorker(QtCore.QThread):
    progress = QtCore.pyqtSignal(int, int, str)
    log_msg = QtCore.pyqtSignal(str)
    finished = QtCore.pyqtSignal(list, dict)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, sources: List[DataSourceItem], rules: List[TopologyRule]):
        super().__init__()
        self.sources = sources
        self.rules = rules
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            errors, stats = run_topology_validation(
                self.sources,
                self.rules,
                on_progress=lambda c, t, m: self.progress.emit(c, t, m),
                on_log=lambda msg: self.log_msg.emit(msg),
                cancel_check=lambda: self._cancelled,
            )
            self.finished.emit(errors, stats)
        except Exception as exc:
            self.failed.emit(str(exc))


class TopoAuditDockWidget(QtWidgets.QDockWidget):
    """Dockable QGIS panel integrating Multi-Format Data Audit & Topology Validation."""

    def __init__(self, iface, parent=None):
        super().__init__("TopoAudit — Spatial Audit & Topology QC", parent)
        self.iface = iface
        self.preview_mgr = MapPreviewManager(iface)

        self.setAllowedAreas(QtCore.Qt.LeftDockWidgetArea | QtCore.Qt.RightDockWidgetArea | QtCore.Qt.BottomDockWidgetArea)
        self.setMinimumWidth(260)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        self._updating_window_flags = False
        self.topLevelChanged.connect(self._on_top_level_changed)

        # State
        self.audit_records: List[AuditRecord] = []
        self.audit_stats: Dict[str, int] = {}
        self.source_map: Dict[str, DataSourceItem] = {}

        self.topology_rules: List[TopologyRule] = []
        self.topology_errors: List[TopologyError] = []
        self._filtered_errors: List[TopologyError] = []
        self._map_selected_error_ids: set = set()
        self.topology_stats: Dict[str, int] = {}
        self._rule_results: Dict[tuple, Dict[str, object]] = {}
        self._pending_run_rules: List[TopologyRule] = []
        self._pending_merge: bool = False
        self._max_display_rows: int = 5000

        self.audit_worker: Optional[AuditWorker] = None
        self.topo_worker: Optional[TopologyWorker] = None
        self._cancel_sync = False
        self._last_ui_pump = 0.0
        self._syncing_err_filters = False
        self._syncing_map_selection = False
        self._applying_styles = False
        self._last_applied_dark: Optional[bool] = None
        self._stat_cards: List[tuple] = []

        self._init_ui()
        self._apply_styles()

        # Connect QGIS Map Canvas selection signal for bidirectional Map <-> Error Table sync
        if self.iface and self.iface.mapCanvas():
            self.iface.mapCanvas().selectionChanged.connect(self._on_canvas_selection_changed)

    def sizeHint(self):
        return QtCore.QSize(320, 620)

    def cleanup(self):
        """Stop any running background workers and disconnect canvas signals before plugin unload."""
        self._cancel_sync = True
        if self.iface and self.iface.mapCanvas():
            try:
                self.iface.mapCanvas().selectionChanged.disconnect(self._on_canvas_selection_changed)
            except (TypeError, RuntimeError):
                log_info("Canvas selectionChanged signal already disconnected.")
        if self.audit_worker and self.audit_worker.isRunning():
            self.audit_worker.cancel()
            self.audit_worker.wait(2000)
        if self.topo_worker and self.topo_worker.isRunning():
            self.topo_worker.cancel()
            self.topo_worker.wait(2000)

    # ==========================================================================
    # Floating / Maximize / Multi-Monitor Window Controls
    # ==========================================================================

    def _on_top_level_changed(self, floating: bool):
        """Enable native Minimize/Maximize buttons when undocked (ideal for dual monitors)."""
        if self._updating_window_flags:
            return
        self._updating_window_flags = True
        try:
            if floating:
                pos = self.pos()
                size = self.size()
                self.setWindowFlags(
                    QtCore.Qt.Window
                    | QtCore.Qt.WindowMinimizeButtonHint
                    | QtCore.Qt.WindowMaximizeButtonHint
                    | QtCore.Qt.WindowCloseButtonHint
                    | QtCore.Qt.WindowSystemMenuHint
                )
                self.move(pos)
                self.resize(max(size.width(), 720), max(size.height(), 560))
                self.show()
                self.raise_()
                self.activateWindow()
            self._sync_window_buttons()
        finally:
            self._updating_window_flags = False

    def _toggle_floating_mode(self):
        if self.isFloating():
            if self.isMaximized():
                self.showNormal()
            self.setFloating(False)
        else:
            self.setFloating(True)
        self._sync_window_buttons()

    def _toggle_maximize_window(self):
        if not self.isFloating():
            self.setFloating(True)
            self.showMaximized()
        elif self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_window_buttons()

    def _open_user_guide(self):
        """Open the online TopoAudit User Guide & Rules Reference in the default browser."""
        QtGui.QDesktopServices.openUrl(
            QtCore.QUrl("https://github.com/krisnaarimjaya/topoaudit/blob/main/docs/USER_GUIDE.md")
        )

    def _open_log_file(self):
        """Open persistent topoaudit.log in the default text editor (Shift+click opens folder)."""
        log_path = get_log_file_path()
        if not os.path.exists(log_path):
            log_info("TopoAudit log initialized.")
        mods = QtWidgets.QApplication.keyboardModifiers()
        target = os.path.dirname(log_path) if (mods & QtCore.Qt.ShiftModifier) else log_path
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(target))

    def _sync_window_buttons(self):
        if not hasattr(self, "btn_toggle_float"):
            return
        if self.isFloating():
            self.btn_toggle_float.setText("Dock")
            self.btn_toggle_float.setToolTip("Attach panel back into QGIS main window")
            self.btn_toggle_max.setText("Restore" if self.isMaximized() else "Maximize")
            self.btn_toggle_max.setToolTip("Toggle full-screen window on current monitor")
        else:
            self.btn_toggle_float.setText("Pop Out")
            self.btn_toggle_float.setToolTip("Undock into a resizable/maximizable window (dual-monitor friendly)")
            self.btn_toggle_max.setText("Maximize")
            self.btn_toggle_max.setToolTip("Pop out and maximize window")

    def changeEvent(self, event):
        super().changeEvent(event)
        ev_type = event.type()
        if ev_type == QtCore.QEvent.Type.WindowStateChange:
            self._sync_window_buttons()
        elif not self._applying_styles and ev_type in (
            QtCore.QEvent.Type.PaletteChange,
            QtCore.QEvent.Type.ApplicationPaletteChange,
        ):
            if hasattr(self, "audit_status_lbl"):
                if is_dark_theme(self) != self._last_applied_dark:
                    QtCore.QTimer.singleShot(0, self._apply_styles)

    # ==========================================================================
    # Table Scrolling & Column Auto-Fit Helpers
    # ==========================================================================

    @staticmethod
    def _configure_table_scrolling(table: QtWidgets.QTableWidget):
        """Ensure smooth pixel-level horizontal & vertical scrolling without squishing columns."""
        header = table.horizontalHeader()
        header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(36)
        table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        table.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        table.setHorizontalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        table.setWordWrap(False)
        table.setTextElideMode(QtCore.Qt.ElideNone)

    @staticmethod
    def _autofit_table_columns(
        table: QtWidgets.QTableWidget,
        fixed_widths: Optional[Dict[int, int]] = None,
        min_widths: Optional[Dict[int, int]] = None,
        max_width: int = 560,
    ):
        """Auto-fit column widths to content so full text is readable via horizontal scroll."""
        fixed_widths = fixed_widths or {}
        min_widths = min_widths or {}
        table.resizeColumnsToContents()
        for col in range(table.columnCount()):
            if col in fixed_widths:
                table.setColumnWidth(col, fixed_widths[col])
                continue
            w = table.columnWidth(col) + 14
            min_w = min_widths.get(col, 48)
            table.setColumnWidth(col, max(min_w, min(w, max_width)))

    # ==========================================================================
    # UI Setup
    # ==========================================================================

    def _init_ui(self):
        root = QtWidgets.QWidget()
        self.setWidget(root)
        main_layout = QtWidgets.QVBoxLayout(root)
        main_layout.setContentsMargins(6, 6, 6, 6)
        main_layout.setSpacing(6)

        # Compact Header with Pop Out / Dock & Maximize buttons
        header = QtWidgets.QFrame()
        header.setObjectName("headerBanner")
        h_lay = QtWidgets.QHBoxLayout(header)
        h_lay.setContentsMargins(10, 6, 10, 6)
        h_lay.setSpacing(6)

        title_lbl = QtWidgets.QLabel("TopoAudit")
        title_lbl.setObjectName("appTitle")
        sub_lbl = QtWidgets.QLabel("Spatial Audit & Topology QC")
        sub_lbl.setObjectName("appSubtitle")
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(0)
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        h_lay.addLayout(title_col)
        h_lay.addStretch()

        self.btn_user_guide = QtWidgets.QPushButton("User Guide")
        self.btn_user_guide.setObjectName("headerBtn")
        self.btn_user_guide.setToolTip(
            "Open the online TopoAudit User Guide & Rules Reference on GitHub"
        )
        self.btn_user_guide.clicked.connect(self._open_user_guide)
        h_lay.addWidget(self.btn_user_guide)

        self.btn_open_log = QtWidgets.QPushButton("Log")
        self.btn_open_log.setObjectName("headerBtn")
        self.btn_open_log.setToolTip("Open topoaudit.log (Shift+Click to open log folder)")
        self.btn_open_log.clicked.connect(self._open_log_file)
        h_lay.addWidget(self.btn_open_log)

        self.btn_toggle_float = QtWidgets.QPushButton("Pop Out")
        self.btn_toggle_float.setObjectName("headerBtn")
        self.btn_toggle_float.clicked.connect(self._toggle_floating_mode)
        h_lay.addWidget(self.btn_toggle_float)

        self.btn_toggle_max = QtWidgets.QPushButton("Maximize")
        self.btn_toggle_max.setObjectName("headerBtn")
        self.btn_toggle_max.clicked.connect(self._toggle_maximize_window)
        h_lay.addWidget(self.btn_toggle_max)

        main_layout.addWidget(header)
        self._sync_window_buttons()

        # Tabs (Clean 2-Tab architecture: 1. Data Audit [+ Optional Schema], 2. Topology & Attribute QC)
        self.tabs = QtWidgets.QTabWidget()
        self.tab_audit = QtWidgets.QWidget()
        self.tab_topo = QtWidgets.QWidget()
        self._schema_template: Optional[dict] = None
        self._schema_layer_selection: Optional[Dict[str, str]] = None
        self._schema_issues: List[SchemaValidationIssue] = []
        self._setup_tab_audit()
        self._setup_tab_topology()
        self.tabs.addTab(self.tab_audit, "1. Data Audit")
        self.tabs.addTab(self.tab_topo, "2. Topology QC")
        main_layout.addWidget(self.tabs)

    def _create_stat_card(self, title: str, value: str, accent_key: str) -> QtWidgets.QFrame:
        card = QtWidgets.QFrame()
        card.setObjectName("statCard")
        card.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        card.setMinimumWidth(46)
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(1)
        t_lbl = QtWidgets.QLabel(title)
        v_lbl = QtWidgets.QLabel(value)
        lay.addWidget(t_lbl)
        lay.addWidget(v_lbl)
        card.title_label = t_lbl
        card.value_label = v_lbl
        self._stat_cards.append((card, accent_key))
        return card

    # --------------------------------------------------------------------------
    # Tab 1: Multi-Format Spatial Data Audit
    # --------------------------------------------------------------------------

    def _setup_tab_audit(self):
        lay = QtWidgets.QVBoxLayout(self.tab_audit)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Input row
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(4)
        self.audit_mode_combo = QtWidgets.QComboBox()
        self.audit_mode_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.audit_mode_combo.setMinimumContentsLength(10)
        self.audit_mode_combo.addItems([
            "Active QGIS Project Layers",
            "Single File / GDB (.gdb, .gpkg, .shp, .geojson)",
            "Batch Folder (Scan All Subfolders)",
        ])
        self.audit_mode_combo.currentIndexChanged.connect(self._on_audit_mode_changed)
        mode_row.addWidget(self.audit_mode_combo, 1)

        self.btn_run_audit = QtWidgets.QPushButton("Run Audit")
        self.btn_run_audit.setObjectName("primaryBtn")
        self.btn_run_audit.clicked.connect(self.start_audit)
        mode_row.addWidget(self.btn_run_audit)

        self.btn_cancel_audit = QtWidgets.QPushButton("Stop")
        self.btn_cancel_audit.setEnabled(False)
        self.btn_cancel_audit.clicked.connect(self.cancel_audit)
        mode_row.addWidget(self.btn_cancel_audit)
        lay.addLayout(mode_row)

        # Path picker row (hidden when Active QGIS Project is selected)
        self.path_row_widget = QtWidgets.QWidget()
        path_row = QtWidgets.QHBoxLayout(self.path_row_widget)
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(4)
        self.path_input = QtWidgets.QLineEdit()
        self.path_input.setPlaceholderText("Select spatial file, .gdb, or folder...")
        path_row.addWidget(self.path_input, 1)
        self.btn_browse_file = QtWidgets.QPushButton("File...")
        self.btn_browse_file.clicked.connect(self._browse_file)
        path_row.addWidget(self.btn_browse_file)
        self.btn_browse_dir = QtWidgets.QPushButton("Folder / GDB...")
        self.btn_browse_dir.clicked.connect(self._browse_folder)
        path_row.addWidget(self.btn_browse_dir)
        self.path_row_widget.setVisible(False)
        lay.addWidget(self.path_row_widget)

        # Optional Schema Template row (checks every audited source/GDB against a schema template)
        schema_row = QtWidgets.QHBoxLayout()
        schema_row.setSpacing(4)
        schema_lbl = QtWidgets.QLabel("Schema:")
        schema_lbl.setToolTip(
            "Optional: load a .json schema template or reference .gpkg/.gdb to automatically validate "
            "layer/field/geometry/SRID structure across every audited source or folder"
        )
        schema_row.addWidget(schema_lbl)
        self.schema_tpl_input = QtWidgets.QLineEdit()
        self.schema_tpl_input.setReadOnly(True)
        self.schema_tpl_input.setPlaceholderText("Optional: .json / .gpkg / .gdb schema template...")
        self.schema_tpl_input.setToolTip(
            "When set, Run Audit automatically checks every audited layer/GDB against this schema template"
        )
        schema_row.addWidget(self.schema_tpl_input, 1)

        self.btn_schema_file = QtWidgets.QPushButton("File...")
        self.btn_schema_file.setToolTip("Load a .json schema template or reference .gpkg / .shp / .geojson file")
        self.btn_schema_file.clicked.connect(self._browse_schema_template_file)
        schema_row.addWidget(self.btn_schema_file)

        self.btn_schema_gdb = QtWidgets.QPushButton(".gdb...")
        self.btn_schema_gdb.setToolTip("Load a reference File Geodatabase (.gdb) as a schema template")
        self.btn_schema_gdb.clicked.connect(self._browse_schema_template_gdb)
        schema_row.addWidget(self.btn_schema_gdb)

        self.btn_schema_pair = QtWidgets.QPushButton("Pair...")
        self.btn_schema_pair.setToolTip("Select specific template layers and pair renamed audited layers")
        self.btn_schema_pair.setEnabled(False)
        self.btn_schema_pair.clicked.connect(self._open_schema_layer_pairing)
        schema_row.addWidget(self.btn_schema_pair)

        self.btn_schema_clear = QtWidgets.QPushButton("×")
        self.btn_schema_clear.setFixedWidth(24)
        self.btn_schema_clear.setToolTip("Clear loaded schema template")
        self.btn_schema_clear.setEnabled(False)
        self.btn_schema_clear.clicked.connect(self._clear_schema_template)
        schema_row.addWidget(self.btn_schema_clear)
        lay.addLayout(schema_row)

        # Stat cards
        cards = QtWidgets.QHBoxLayout()
        cards.setSpacing(4)
        self.card_sources = self._create_stat_card("SOURCES", "0", "kpi_sources")
        self.card_layers = self._create_stat_card("LAYERS", "0", "kpi_layers")
        self.card_features = self._create_stat_card("FEATURES", "0", "kpi_features")
        self.card_empty = self._create_stat_card("EMPTY", "0", "kpi_empty")
        self.card_nosrid = self._create_stat_card("NO SRID", "0", "kpi_nosrid")
        for c in (self.card_sources, self.card_layers, self.card_features, self.card_empty, self.card_nosrid):
            cards.addWidget(c, 1)
        lay.addLayout(cards)

        # Search & Filter row
        f_row = QtWidgets.QHBoxLayout()
        f_row.setSpacing(4)
        self.audit_search = QtWidgets.QLineEdit()
        self.audit_search.setMinimumWidth(60)
        self.audit_search.setPlaceholderText("Filter layer, source, dataset, CRS...")
        self.audit_search.textChanged.connect(self._filter_audit_table)
        f_row.addWidget(self.audit_search, 1)

        self.audit_status_filter = QtWidgets.QComboBox()
        self.audit_status_filter.addItems(["All", "OK", "EMPTY (0)", "NO SRID", "SCHEMA ERR"])
        self.audit_status_filter.currentIndexChanged.connect(self._filter_audit_table)
        f_row.addWidget(self.audit_status_filter)
        lay.addLayout(f_row)

        # Action & Export row
        ax_row = QtWidgets.QHBoxLayout()
        ax_row.setSpacing(4)
        self.btn_load_to_map = QtWidgets.QPushButton("Load to Map")
        self.btn_load_to_map.setToolTip("Load selected audited layer(s) into the active QGIS Map Canvas")
        self.btn_load_to_map.setEnabled(False)
        self.btn_load_to_map.clicked.connect(self._load_selected_audit_layers_to_map)
        ax_row.addWidget(self.btn_load_to_map)

        self.btn_schema_report = QtWidgets.QPushButton("Schema Report")
        self.btn_schema_report.setToolTip("View detailed structural schema validation issues across audited sources")
        self.btn_schema_report.setVisible(False)
        self.btn_schema_report.clicked.connect(self._open_schema_report_dialog)
        ax_row.addWidget(self.btn_schema_report)

        self.btn_export_tpl = QtWidgets.QPushButton("Save Tpl")
        self.btn_export_tpl.setToolTip("Save current audited layer structure as a starter .json schema template")
        self.btn_export_tpl.setEnabled(False)
        self.btn_export_tpl.clicked.connect(self._export_schema_template_from_audit)
        ax_row.addWidget(self.btn_export_tpl)

        ax_row.addStretch()
        self.btn_audit_xlsx = QtWidgets.QPushButton("Excel")
        self.btn_audit_xlsx.setToolTip("Export Audit Report to Excel (.xlsx)")
        self.btn_audit_xlsx.setObjectName("successBtn")
        self.btn_audit_xlsx.setEnabled(False)
        self.btn_audit_xlsx.clicked.connect(self._export_audit_excel)
        ax_row.addWidget(self.btn_audit_xlsx)

        self.btn_audit_csv = QtWidgets.QPushButton("CSV")
        self.btn_audit_csv.setToolTip("Export Audit Report to CSV (.csv)")
        self.btn_audit_csv.setEnabled(False)
        self.btn_audit_csv.clicked.connect(self._export_audit_csv)
        ax_row.addWidget(self.btn_audit_csv)
        lay.addLayout(ax_row)

        # Audit Table (horizontal scroll enabled, smooth pixel scrolling, multi-select + right-click Load to Map)
        self.audit_table = QtWidgets.QTableWidget()
        headers = [
            "No", "Source", "Format", "Dataset", "Layer",
            "Geometry", "Dim", "SRID", "CRS", "Records", "PK", "GlobalID", "QC"
        ]
        self.audit_table.setColumnCount(len(headers))
        self.audit_table.setHorizontalHeaderLabels(headers)
        self.audit_table.verticalHeader().setVisible(False)
        self.audit_table.setAlternatingRowColors(True)
        self.audit_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.audit_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.audit_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.audit_table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.audit_table.customContextMenuRequested.connect(self._on_audit_context_menu)
        self.audit_table.setSortingEnabled(True)
        self.audit_table.setMinimumHeight(56)
        self.audit_table.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Ignored)
        self._configure_table_scrolling(self.audit_table)
        self.audit_table.cellDoubleClicked.connect(self._on_audit_row_double_clicked)
        lay.addWidget(self.audit_table, 1)

        # Status & progress
        s_row = QtWidgets.QHBoxLayout()
        self.audit_status_lbl = QtWidgets.QLabel("Ready. Double-click a row to inspect attribute fields.")
        self.audit_status_lbl.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.audit_status_lbl.setStyleSheet("color: #475569; font-size: 8.5pt;")
        s_row.addWidget(self.audit_status_lbl, 1)
        self.audit_progress = QtWidgets.QProgressBar()
        self.audit_progress.setVisible(False)
        self.audit_progress.setFixedWidth(120)
        s_row.addWidget(self.audit_progress)
        lay.addLayout(s_row)

    # --------------------------------------------------------------------------
    # Tab 2: Topology Validation & Live Map Preview
    # --------------------------------------------------------------------------

    def _setup_tab_topology(self):
        lay = QtWidgets.QVBoxLayout(self.tab_topo)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        # Target & Tolerance row
        t_row = QtWidgets.QHBoxLayout()
        t_row.setSpacing(4)
        t_row.addWidget(QtWidgets.QLabel("Target:"))
        self.topo_source_combo = QtWidgets.QComboBox()
        self.topo_source_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.topo_source_combo.setMinimumContentsLength(8)
        self.topo_source_combo.addItem("(Run Tab 1 Audit first)")
        t_row.addWidget(self.topo_source_combo, 1)

        self.topo_batch_cb = QtWidgets.QCheckBox("All")
        self.topo_batch_cb.setToolTip("Validate across all audited data sources")
        t_row.addWidget(self.topo_batch_cb)
        lay.addLayout(t_row)

        # Vertical splitter: Top = Rule Matrix, Bottom = Error Results (freely resizable!)
        self.topo_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.topo_splitter.setChildrenCollapsible(False)

        # --- Top pane: Rule Matrix ---
        rules_pane = QtWidgets.QWidget()
        rules_lay = QtWidgets.QVBoxLayout(rules_pane)
        rules_lay.setContentsMargins(0, 0, 0, 2)
        rules_lay.setSpacing(4)

        r_bar1 = QtWidgets.QHBoxLayout()
        r_bar1.setSpacing(3)
        self.btn_gen_rules = QtWidgets.QPushButton("Auto Rules")
        self.btn_gen_rules.setToolTip("Auto-Generate Default Topology Rules from Tab 1 Audit")
        self.btn_gen_rules.setObjectName("tealBtn")
        self.btn_gen_rules.setEnabled(False)
        self.btn_gen_rules.clicked.connect(self._generate_rules_from_audit)
        r_bar1.addWidget(self.btn_gen_rules)

        self.btn_add_rule = QtWidgets.QPushButton("+ Add")
        self.btn_add_rule.setToolTip("Add a custom topology rule")
        self.btn_add_rule.clicked.connect(self._open_add_rule_dialog)
        r_bar1.addWidget(self.btn_add_rule)

        self.btn_edit_rule = QtWidgets.QPushButton("Edit")
        self.btn_edit_rule.setToolTip("Edit selected rule tolerance, severity, and parameters (or double-click row)")
        self.btn_edit_rule.clicked.connect(lambda: self._open_edit_rule_dialog(None))
        r_bar1.addWidget(self.btn_edit_rule)

        self.btn_del_rule = QtWidgets.QPushButton("- Del")
        self.btn_del_rule.setToolTip("Remove selected rule(s)")
        self.btn_del_rule.clicked.connect(self._delete_selected_rule)
        r_bar1.addWidget(self.btn_del_rule)

        self.btn_clear_rules = QtWidgets.QPushButton("Clear")
        self.btn_clear_rules.setToolTip("Clear all topology rules")
        self.btn_clear_rules.clicked.connect(self._clear_all_rules)
        r_bar1.addWidget(self.btn_clear_rules)
        r_bar1.addStretch()
        rules_lay.addLayout(r_bar1)

        r_bar2 = QtWidgets.QHBoxLayout()
        r_bar2.setSpacing(3)
        self.btn_load_json = QtWidgets.QPushButton("Load Rules")
        self.btn_load_json.setToolTip("Load topology rules from JSON file")
        self.btn_load_json.clicked.connect(self._load_rules_json)
        r_bar2.addWidget(self.btn_load_json)

        self.btn_save_json = QtWidgets.QPushButton("Save Rules")
        self.btn_save_json.setToolTip("Save topology rules to JSON file")
        self.btn_save_json.clicked.connect(self._save_rules_json)
        r_bar2.addWidget(self.btn_save_json)
        r_bar2.addStretch()
        rules_lay.addLayout(r_bar2)

        self.rule_table = QtWidgets.QTableWidget()
        self.rule_table.setColumnCount(9)
        self.rule_table.setHorizontalHeaderLabels(["On", "ID", "Layer (A)", "Rule", "Ref (B)", "Tol (m)", "Severity", "Params", "Result"])
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.setAlternatingRowColors(True)
        self.rule_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._configure_table_scrolling(self.rule_table)
        self.rule_table.cellDoubleClicked.connect(self._on_rule_row_double_clicked)
        self.rule_table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.rule_table.customContextMenuRequested.connect(self._on_rule_context_menu)
        self.rule_table.setColumnWidth(0, 36)
        self.rule_table.setColumnWidth(1, 56)
        self.rule_table.setColumnWidth(2, 140)
        self.rule_table.setColumnWidth(3, 180)
        self.rule_table.setColumnWidth(4, 110)
        self.rule_table.setColumnWidth(5, 68)
        self.rule_table.setColumnWidth(6, 76)
        self.rule_table.setColumnWidth(7, 140)
        self.rule_table.setColumnWidth(8, 108)
        self.rule_table.setMinimumHeight(56)
        self.rule_table.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Ignored)
        rules_lay.addWidget(self.rule_table, 1)

        self.topo_splitter.addWidget(rules_pane)

        # --- Bottom pane: Execution, Error Stats, Filters & Error Table ---
        errors_pane = QtWidgets.QWidget()
        errors_lay = QtWidgets.QVBoxLayout(errors_pane)
        errors_lay.setContentsMargins(0, 4, 0, 0)
        errors_lay.setSpacing(6)

        # Execution & Map Preview bar
        e_bar = QtWidgets.QHBoxLayout()
        e_bar.setSpacing(4)
        self.btn_run_topo = QtWidgets.QPushButton("Run QC")
        self.btn_run_topo.setToolTip("Run enabled topology rules (right-click any rule row to run that rule only)")
        self.btn_run_topo.setObjectName("primaryBtn")
        self.btn_run_topo.clicked.connect(lambda: self.start_topology_validation(None))
        e_bar.addWidget(self.btn_run_topo)

        self.btn_cancel_topo = QtWidgets.QPushButton("Stop")
        self.btn_cancel_topo.setEnabled(False)
        self.btn_cancel_topo.clicked.connect(self.cancel_topology_validation)
        e_bar.addWidget(self.btn_cancel_topo)

        self.btn_preview_map = QtWidgets.QPushButton("Preview")
        self.btn_preview_map.setToolTip("Render error layers on QGIS Map Canvas")
        self.btn_preview_map.setEnabled(False)
        self.btn_preview_map.clicked.connect(self._render_preview_on_map)
        e_bar.addWidget(self.btn_preview_map)

        self.btn_clear_map = QtWidgets.QPushButton("Clear Map")
        self.btn_clear_map.setToolTip("Remove TopoAudit preview layers from Map Canvas")
        self.btn_clear_map.clicked.connect(self.preview_mgr.clear_preview_layers)
        e_bar.addWidget(self.btn_clear_map)

        self.btn_clear_errors = QtWidgets.QPushButton("Clear Errors")
        self.btn_clear_errors.setToolTip("Clear all accumulated topology errors and rule results")
        self.btn_clear_errors.clicked.connect(self._clear_topology_errors)
        e_bar.addWidget(self.btn_clear_errors)

        self.keep_results_cb = QtWidgets.QCheckBox("Keep")
        self.keep_results_cb.setChecked(True)
        self.keep_results_cb.setToolTip(
            "Incremental QC mode: keep existing errors & FIXED statuses from other rules; "
            "only replace results for the rule(s) currently executed."
        )
        e_bar.addWidget(self.keep_results_cb)

        e_bar.addStretch()
        errors_lay.addLayout(e_bar)

        # Error Stat cards
        ecards = QtWidgets.QHBoxLayout()
        ecards.setSpacing(4)
        self.card_err_total = self._create_stat_card("TOTAL ERRORS", "0", "kpi_err_total")
        self.card_err_crit = self._create_stat_card("CRITICAL", "0", "kpi_err_crit")
        self.card_err_warn = self._create_stat_card("WARNING", "0", "kpi_err_warn")
        for c in (self.card_err_total, self.card_err_crit, self.card_err_warn):
            ecards.addWidget(c, 1)
        errors_lay.addLayout(ecards)

        # Error Cascading Filter grid (2 compact rows x 3 columns so docked panel can shrink very narrow!)
        ef_grid = QtWidgets.QGridLayout()
        ef_grid.setContentsMargins(0, 0, 0, 0)
        ef_grid.setHorizontalSpacing(4)
        ef_grid.setVerticalSpacing(4)

        def _make_filter_combo(default_label: str, tooltip: str) -> QtWidgets.QComboBox:
            cb = QtWidgets.QComboBox()
            cb.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(4)
            cb.setMinimumWidth(64)
            cb.setToolTip(tooltip)
            cb.addItem(default_label, None)
            cb.currentIndexChanged.connect(self._on_error_filter_changed)
            return cb

        self.err_layer_filter = _make_filter_combo("All Layers", "Filter errors by Layer (cascading)")
        self.err_rule_filter = _make_filter_combo("All Rules", "Filter errors by Rule (cascading)")
        self.err_sev_filter = _make_filter_combo("All Severity", "Filter errors by Severity (cascading)")
        self.err_geom_filter = _make_filter_combo("All Geom", "Filter errors by Geometry Type (cascading)")
        self.err_status_filter = _make_filter_combo("All Status", "Filter errors by Repair Status (cascading)")

        self.btn_reset_err_filter = QtWidgets.QPushButton("Reset")
        self.btn_reset_err_filter.setToolTip("Reset all error filters")
        self.btn_reset_err_filter.clicked.connect(self._reset_error_filters)

        ef_grid.addWidget(self.err_layer_filter, 0, 0)
        ef_grid.addWidget(self.err_rule_filter, 0, 1)
        ef_grid.addWidget(self.err_sev_filter, 0, 2)
        ef_grid.addWidget(self.err_geom_filter, 1, 0)
        ef_grid.addWidget(self.err_status_filter, 1, 1)
        ef_grid.addWidget(self.btn_reset_err_filter, 1, 2)
        ef_grid.setColumnStretch(0, 1)
        ef_grid.setColumnStretch(1, 1)
        ef_grid.setColumnStretch(2, 1)
        errors_lay.addLayout(ef_grid)

        # Error Export & Filter Count row
        ex_bar = QtWidgets.QHBoxLayout()
        ex_bar.setSpacing(4)
        self.err_count_lbl = QtWidgets.QLabel("Showing 0 / 0")
        self.err_count_lbl.setStyleSheet("color: #64748B; font-size: 8pt;")
        ex_bar.addWidget(self.err_count_lbl)

        self.err_selected_only_cb = QtWidgets.QCheckBox("Selected")
        self.err_selected_only_cb.setToolTip(
            "Show only currently selected error rows (updates automatically when selecting markers on Error_Point / Error_Line / Error_Polygon)"
        )
        self.err_selected_only_cb.toggled.connect(self._on_error_filter_changed)
        ex_bar.addWidget(self.err_selected_only_cb)

        ex_bar.addStretch()

        self.err_export_filtered_cb = QtWidgets.QCheckBox("Filtered")
        self.err_export_filtered_cb.setToolTip("When checked, export only the currently filtered/visible errors in the table")
        ex_bar.addWidget(self.err_export_filtered_cb)

        self.btn_topo_gpkg = QtWidgets.QPushButton("GPKG")
        self.btn_topo_gpkg.setToolTip("Export topology errors to GeoPackage (.gpkg)")
        self.btn_topo_gpkg.setEnabled(False)
        self.btn_topo_gpkg.clicked.connect(self._export_topology_gpkg)
        ex_bar.addWidget(self.btn_topo_gpkg)

        self.btn_topo_xlsx = QtWidgets.QPushButton("Excel")
        self.btn_topo_xlsx.setObjectName("successBtn")
        self.btn_topo_xlsx.setEnabled(False)
        self.btn_topo_xlsx.clicked.connect(self._export_topology_excel)
        ex_bar.addWidget(self.btn_topo_xlsx)

        self.btn_topo_csv = QtWidgets.QPushButton("CSV")
        self.btn_topo_csv.setEnabled(False)
        self.btn_topo_csv.clicked.connect(self._export_topology_csv)
        ex_bar.addWidget(self.btn_topo_csv)
        errors_lay.addLayout(ex_bar)

        # Error Table (click row -> Zoom & Flash; right-click -> Interactive Repair Menu)
        self.error_table = QtWidgets.QTableWidget()
        self.error_table.setColumnCount(8)
        self.error_table.setHorizontalHeaderLabels([
            "No", "Layer", "FID", "Rule", "Severity", "Geom", "Description", "Status"
        ])
        self.error_table.verticalHeader().setVisible(False)
        self.error_table.setAlternatingRowColors(True)
        self.error_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.error_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.error_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.error_table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.error_table.customContextMenuRequested.connect(self._on_error_context_menu)
        self.error_table.setSortingEnabled(True)
        self.error_table.setMinimumHeight(56)
        self.error_table.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Ignored)
        self._configure_table_scrolling(self.error_table)
        self.error_table.setColumnWidth(0, 44)
        self.error_table.setColumnWidth(1, 130)
        self.error_table.setColumnWidth(2, 76)
        self.error_table.setColumnWidth(3, 180)
        self.error_table.setColumnWidth(4, 76)
        self.error_table.setColumnWidth(5, 76)
        self.error_table.setColumnWidth(6, 260)
        self.error_table.setColumnWidth(7, 78)
        self.error_table.cellClicked.connect(self._on_error_row_clicked)
        errors_lay.addWidget(self.error_table, 1)

        self.topo_splitter.addWidget(errors_pane)
        self.topo_splitter.setSizes([140, 260])
        self.topo_splitter.setMinimumHeight(140)
        self.topo_splitter.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Ignored)
        lay.addWidget(self.topo_splitter, 1)

        ts_row = QtWidgets.QHBoxLayout()
        self.topo_status_lbl = QtWidgets.QLabel(
            "Click a row to zoom & flash; right-click for interactive repair (Ctrl+Z Undo supported)."
        )
        self.topo_status_lbl.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.topo_status_lbl.setStyleSheet("color: #475569; font-size: 8.5pt;")
        ts_row.addWidget(self.topo_status_lbl, 1)
        self.topo_progress = QtWidgets.QProgressBar()
        self.topo_progress.setVisible(False)
        self.topo_progress.setFixedWidth(110)
        ts_row.addWidget(self.topo_progress)
        lay.addLayout(ts_row)

    # ==========================================================================
    # Tab 1 Logic
    # ==========================================================================

    def _on_audit_mode_changed(self, idx: int):
        self.path_row_widget.setVisible(idx != 0)
        self.btn_browse_file.setVisible(idx == 1)

    def _browse_file(self):
        fp, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Spatial File",
            "",
            "Spatial Data (*.gpkg *.shp *.geojson *.json);;All Files (*.*)",
        )
        if fp:
            self.path_input.setText(os.path.normpath(fp))

    def _browse_folder(self):
        dp = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select Folder or File Geodatabase (.gdb)", "", QtWidgets.QFileDialog.ShowDirsOnly
        )
        if dp:
            self.path_input.setText(os.path.normpath(dp))

    def start_audit(self):
        mode = self.audit_mode_combo.currentIndex()
        if mode == 0:
            sources = [DataSourceItem("Active QGIS Project", QGIS_PROJECT_SOURCE_ID, "QGIS_PROJECT")]
        else:
            target = self.path_input.text().strip()
            sources = discover_sources(target, batch_mode=(mode == 2))
            if not sources:
                QtWidgets.QMessageBox.warning(
                    self, "No Data Found", "No supported spatial sources (.gdb, .gpkg, .shp, .geojson) found."
                )
                return

        self.audit_records.clear()
        self.audit_table.setSortingEnabled(False)
        self.audit_table.setRowCount(0)
        self.card_sources.value_label.setText(str(len(sources)))
        self.card_layers.value_label.setText("0")
        self.card_features.value_label.setText("0")
        self.card_empty.value_label.setText("0")
        self.card_nosrid.value_label.setText("0")

        self.btn_run_audit.setEnabled(False)
        self.btn_cancel_audit.setEnabled(True)
        self.btn_audit_xlsx.setEnabled(False)
        self.btn_audit_csv.setEnabled(False)
        self.audit_progress.setVisible(True)
        self.audit_progress.setValue(0)
        self._cancel_sync = False

        if mode == 0:
            # Active QGIS Project layers live on the main Qt thread -> inspect safely with processEvents
            records, stats = audit_sources(
                sources,
                on_record=self._append_audit_row,
                on_progress=self._on_audit_progress_sync,
                cancel_check=lambda: self._cancel_sync,
            )
            self._on_audit_finished(records, stats)
        else:
            self.audit_worker = AuditWorker(sources)
            self.audit_worker.progress.connect(self._on_audit_progress)
            self.audit_worker.record_found.connect(self._append_audit_row)
            self.audit_worker.finished.connect(self._on_audit_finished)
            self.audit_worker.failed.connect(self._on_audit_failed)
            self.audit_worker.start()

    def cancel_audit(self):
        self._cancel_sync = True
        if self.audit_worker and self.audit_worker.isRunning():
            self.audit_worker.cancel()
        self.btn_cancel_audit.setEnabled(False)
        self.audit_status_lbl.setText("Cancelling audit...")

    def _on_audit_progress_sync(self, current: int, total: int, msg: str):
        self._on_audit_progress(current, total, msg)
        QtWidgets.QApplication.processEvents()

    def _on_audit_progress(self, current: int, total: int, msg: str):
        self.audit_progress.setValue(int((current / max(1, total)) * 100))
        self.audit_status_lbl.setText(msg)

    def _append_audit_row(self, rec: AuditRecord):
        self.audit_records.append(rec)
        row = self.audit_table.rowCount()
        self.audit_table.insertRow(row)

        no_item = NumericItem(row + 1)
        no_item.setTextAlignment(QtCore.Qt.AlignCenter)
        no_item.setData(QtCore.Qt.UserRole, rec)
        self.audit_table.setItem(row, 0, no_item)
        self.audit_table.setItem(row, 1, QtWidgets.QTableWidgetItem(rec.source_name))
        self.audit_table.setItem(row, 2, QtWidgets.QTableWidgetItem(rec.source_format))
        self.audit_table.setItem(row, 3, QtWidgets.QTableWidgetItem(rec.feature_dataset))
        self.audit_table.setItem(row, 4, QtWidgets.QTableWidgetItem(rec.layer_name))
        self.audit_table.setItem(row, 5, QtWidgets.QTableWidgetItem(rec.geom_type))
        self.audit_table.setItem(row, 6, QtWidgets.QTableWidgetItem(rec.dimension))

        pal = get_theme_palette(self)
        srid_item = QtWidgets.QTableWidgetItem(rec.srid)
        if rec.srid == "Undefined":
            srid_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_crit"])))
        self.audit_table.setItem(row, 7, srid_item)
        self.audit_table.setItem(row, 8, QtWidgets.QTableWidgetItem(rec.crs_name))

        cnt_item = NumericItem(rec.record_count)
        cnt_item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        if rec.record_count == 0:
            cnt_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_warn"])))
        self.audit_table.setItem(row, 9, cnt_item)

        self.audit_table.setItem(row, 10, QtWidgets.QTableWidgetItem(rec.primary_key))
        self.audit_table.setItem(row, 11, QtWidgets.QTableWidgetItem(rec.global_id))

        qc_item = QtWidgets.QTableWidgetItem(rec.qc_status)
        qc_item.setTextAlignment(QtCore.Qt.AlignCenter)
        qc_item.setForeground(
            QtGui.QBrush(QtGui.QColor(pal["status_ok"] if rec.qc_status == "OK" else pal["status_crit"]))
        )
        self.audit_table.setItem(row, 12, qc_item)

    def _on_audit_finished(self, records: List[AuditRecord], stats: Dict[str, int]):
        self.audit_stats = stats
        self.audit_table.setSortingEnabled(True)
        self._autofit_table_columns(self.audit_table, fixed_widths={0: 44}, max_width=420)
        self._filter_audit_table()

        self.btn_run_audit.setEnabled(True)
        self.btn_cancel_audit.setEnabled(False)
        self.audit_progress.setVisible(False)
        self.btn_audit_xlsx.setEnabled(len(records) > 0 and HAS_OPENPYXL)
        self.btn_audit_csv.setEnabled(len(records) > 0)
        self.btn_load_to_map.setEnabled(len(records) > 0)
        self.btn_export_tpl.setEnabled(len(records) > 0)

        # If a schema template is configured, automatically validate structure across all audited sources
        self._run_inline_schema_check()

        self.card_sources.value_label.setText(f"{stats.get('total_sources', 0):,}")
        self.card_layers.value_label.setText(f"{stats.get('total_layers', 0):,}")
        self.card_features.value_label.setText(f"{stats.get('total_features', 0):,}")
        self.card_empty.value_label.setText(f"{stats.get('empty_layers', 0):,}")
        self.card_nosrid.value_label.setText(f"{stats.get('undefined_srid', 0):,}")
        self.audit_status_lbl.setText(
            f"Done: {stats.get('total_layers', 0)} layers across {stats.get('total_sources', 0)} source(s)."
        )

        # Sync available sources to Tab 2
        self._sync_sources_to_topology(records)

    def _on_audit_failed(self, err_msg: str):
        self.btn_run_audit.setEnabled(True)
        self.btn_cancel_audit.setEnabled(False)
        self.audit_progress.setVisible(False)
        self.audit_status_lbl.setText(f"Audit failed: {err_msg}")
        QtWidgets.QMessageBox.critical(self, "Audit Error", err_msg)

    def _filter_audit_table(self):
        q = self.audit_search.text().strip().lower()
        st = self.audit_status_filter.currentIndex()
        for row in range(self.audit_table.rowCount()):
            txt = " ".join(
                (self.audit_table.item(row, c).text().lower() if self.audit_table.item(row, c) else "")
                for c in (1, 3, 4, 7, 8)
            )
            match_q = (not q) or (q in txt)
            qc = self.audit_table.item(row, 12).text() if self.audit_table.item(row, 12) else ""
            match_st = (
                st == 0
                or (st == 1 and qc == "OK")
                or (st == 2 and "EMPTY" in qc)
                or (st == 3 and "NO SRID" in qc)
                or (st == 4 and "SCHEMA" in qc)
            )
            self.audit_table.setRowHidden(row, not (match_q and match_st))

    def _on_audit_row_double_clicked(self, row: int, _col: int):
        item = self.audit_table.item(row, 0)
        if not item:
            return
        rec: Optional[AuditRecord] = item.data(QtCore.Qt.UserRole)
        if rec:
            FieldDetailDialog(rec.layer_name, rec.fields_info, self).exec()

    def _on_audit_context_menu(self, pos: QtCore.QPoint):
        idx = self.audit_table.indexAt(pos)
        if not idx.isValid():
            return
        if not self.audit_table.selectionModel().isRowSelected(idx.row(), QtCore.QModelIndex()):
            self.audit_table.selectRow(idx.row())

        menu = QtWidgets.QMenu(self)
        act_load = menu.addAction("Load Selected Layer(s) to Map")
        act_load.triggered.connect(self._load_selected_audit_layers_to_map)
        act_fields = menu.addAction("Inspect Attribute Schema...")
        act_fields.triggered.connect(lambda: self._on_audit_row_double_clicked(idx.row(), 0))
        menu.exec(self.audit_table.viewport().mapToGlobal(pos))

    def _load_selected_audit_layers_to_map(self):
        rows = sorted({idx.row() for idx in self.audit_table.selectedIndexes()})
        if not rows:
            QtWidgets.QMessageBox.information(self, "Load to Map", "Select one or more rows in the Audit table first.")
            return
        project = QgsProject.instance()
        if not project:
            return
        loaded = 0
        skipped_active = 0
        failed = 0
        for r in rows:
            if self.audit_table.isRowHidden(r):
                continue
            item = self.audit_table.item(r, 0)
            rec: Optional[AuditRecord] = item.data(QtCore.Qt.UserRole) if item else None
            if rec is None:
                continue
            if rec.source_path == QGIS_PROJECT_SOURCE_ID:
                skipped_active += 1
                continue
            lyr = open_vector_layer(rec.source_path, rec.layer_name, rec.source_format)
            if lyr is not None and lyr.isValid():
                project.addMapLayer(lyr)
                loaded += 1
            else:
                failed += 1
        if loaded > 0 and self.iface and self.iface.mapCanvas():
            self.iface.mapCanvas().refresh()
        parts = [f"Loaded {loaded} layer(s) to QGIS Map."]
        if skipped_active:
            parts.append(f"{skipped_active} already in active project.")
        if failed:
            parts.append(f"{failed} failed to open.")
        self.audit_status_lbl.setText(" ".join(parts))

    # ------------------------------------------------------------------
    # Tab 1 Optional Schema Template Validation Handlers
    # ------------------------------------------------------------------

    def _browse_schema_template_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Schema Template or Reference Spatial File",
            "",
            "Templates & Spatial Files (*.json *.gpkg *.shp *.geojson);;JSON Templates (*.json);;All Files (*)",
        )
        if path:
            self._load_schema_template_path(path)

    def _browse_schema_template_gdb(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select Reference File Geodatabase (.gdb)"
        )
        if path:
            self._load_schema_template_path(path)

    def _load_schema_template_path(self, path: str):
        try:
            tpl = load_schema_template(path)
            self._schema_template = tpl
            self._schema_layer_selection = None
            self.schema_tpl_input.setText(path)
            self.btn_schema_pair.setEnabled(True)
            self.btn_schema_clear.setEnabled(True)
            n_l = len(tpl.get("layers", []))
            self.audit_status_lbl.setText(
                f"Schema template loaded: {os.path.basename(path)} ({n_l} layer(s))."
            )
            if self.audit_records:
                self._run_inline_schema_check()
        except Exception as exc:
            self._schema_template = None
            self._schema_layer_selection = None
            self.btn_schema_pair.setEnabled(False)
            self.btn_schema_clear.setEnabled(False)
            QtWidgets.QMessageBox.warning(self, "Schema Template Error", str(exc))

    def _clear_schema_template(self):
        self._schema_template = None
        self._schema_layer_selection = None
        self._schema_issues = []
        self.schema_tpl_input.clear()
        self.btn_schema_pair.setEnabled(False)
        self.btn_schema_clear.setEnabled(False)
        self.btn_schema_report.setVisible(False)
        # Restore original base QC labels in Tab 1 table
        pal = get_theme_palette(self)
        for row in range(self.audit_table.rowCount()):
            no_item = self.audit_table.item(row, 0)
            rec = no_item.data(QtCore.Qt.UserRole) if no_item else None
            if isinstance(rec, AuditRecord):
                qc_item = self.audit_table.item(row, 12)
                if qc_item:
                    qc_item.setText(rec.qc_status)
                    qc_item.setToolTip("")
                    qc_item.setForeground(
                        QtGui.QBrush(QtGui.QColor(pal["status_ok"] if rec.qc_status == "OK" else pal["status_crit"]))
                    )
        self._filter_audit_table()
        self.audit_status_lbl.setText("Schema template cleared.")

    def _open_schema_layer_pairing(self):
        if not self._schema_template:
            return
        audited_names = sorted({r.layer_name for r in self.audit_records})
        if not audited_names:
            # Discover candidate layer names immediately before Run Audit so user only needs 1 Audit run!
            mode = self.audit_mode_combo.currentIndex()
            if mode == 0:
                audited_names = sorted({lyr.name() for lyr in get_active_qgis_vector_layers()})
            else:
                p = self.path_input.text().strip()
                if p and os.path.exists(p):
                    found = set()
                    for src in discover_sources(p):
                        found.update(_list_sublayers(src))
                    audited_names = sorted(found)

        dlg = TemplateLayerMappingDialog(
            template_layers=self._schema_template.get("layers", []),
            audited_layer_names=audited_names,
            current_selection=self._schema_layer_selection,
            parent=self,
        )
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self._schema_layer_selection = dlg.get_selection()
            if self.audit_records:
                self._run_inline_schema_check()

    def _export_schema_template_from_audit(self):
        if not self.audit_records:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save Starter Schema Template JSON",
            "topoaudit_schema_template.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        tpl = build_schema_template_from_records(self.audit_records, strict_extra_layers=False, include_srid=True)
        save_schema_template(tpl, path)
        QtWidgets.QMessageBox.information(self, "Template Saved", f"Saved schema template to:\n{path}")

    def _run_inline_schema_check(self):
        if not self._schema_template or not self.audit_records:
            self._schema_issues = []
            self.btn_schema_report.setVisible(False)
            return

        tpl = dict(self._schema_template)
        tpl["strict_extra_layers"] = True
        if self._schema_layer_selection is not None:
            filtered_specs = []
            for lspec in self._schema_template.get("layers", []):
                lname = str(lspec.get("layer_name", "")).strip()
                if lname in self._schema_layer_selection:
                    spec_copy = dict(lspec)
                    paired = self._schema_layer_selection[lname]
                    if paired:
                        spec_copy["target_layer"] = paired
                    filtered_specs.append(spec_copy)
            tpl["layers"] = filtered_specs

        issues = validate_schema_by_source(self.audit_records, tpl, structural_only=True)
        self._schema_issues = issues

        # Index issues by (source_name, layer_name_lower) to annotate Tab 1 QC column
        by_src_layer: Dict[tuple, List[SchemaValidationIssue]] = {}
        for iss in issues:
            key = (iss.source_name, iss.layer_name.lower())
            by_src_layer.setdefault(key, []).append(iss)

        pal = get_theme_palette(self)
        for row in range(self.audit_table.rowCount()):
            no_item = self.audit_table.item(row, 0)
            rec = no_item.data(QtCore.Qt.UserRole) if no_item else None
            qc_item = self.audit_table.item(row, 12)
            if not isinstance(rec, AuditRecord) or qc_item is None:
                continue
            l_issues = by_src_layer.get((rec.source_name, rec.layer_name.lower()), [])
            if l_issues:
                has_crit = any(i.severity == "CRITICAL" for i in l_issues)
                badge = f"SCHEMA ERR ({len(l_issues)})"
                qc_text = badge if rec.qc_status == "OK" else f"{rec.qc_status} | {badge}"
                qc_item.setText(qc_text)
                qc_item.setToolTip("\n".join(f"[{i.severity}] {i.check_type}: {i.description}" for i in l_issues[:10]))
                qc_item.setForeground(
                    QtGui.QBrush(QtGui.QColor(pal["status_crit"] if has_crit else pal["status_warn"]))
                )
            else:
                qc_item.setText(rec.qc_status)
                qc_item.setToolTip("Schema structure matches template.")
                qc_item.setForeground(
                    QtGui.QBrush(QtGui.QColor(pal["status_ok"] if rec.qc_status == "OK" else pal["status_crit"]))
                )

        n_iss = len(issues)
        self.btn_schema_report.setText(f"Schema Issues ({n_iss})" if n_iss > 0 else "Schema OK (0)")
        self.btn_schema_report.setVisible(True)
        self._filter_audit_table()
        self.audit_status_lbl.setText(
            f"Done: {len(self.audit_records)} layers audited | Schema check: {n_iss} issue(s) found."
        )

    def _open_schema_report_dialog(self):
        tpl_name = os.path.basename(self.schema_tpl_input.text().strip()) if self.schema_tpl_input.text().strip() else ""
        dlg = SchemaReportDialog(self._schema_issues, template_label=tpl_name, parent=self)
        dlg.exec()

    def _export_audit_excel(self):
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Audit Excel", f"TopoAudit_Data_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx", "Excel (*.xlsx)"
        )
        if not fp:
            return
        try:
            export_audit_excel(self.audit_records, self.audit_stats, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved:\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    def _export_audit_csv(self):
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Audit CSV", f"TopoAudit_Data_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv", "CSV (*.csv)"
        )
        if not fp:
            return
        try:
            export_audit_csv(self.audit_records, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved:\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    # ==========================================================================
    # Tab 2 Logic (Topology Validation + Live Map Canvas Preview)
    # ==========================================================================

    def _sync_sources_to_topology(self, records: List[AuditRecord]):
        self.source_map.clear()
        for r in records:
            if r.source_name not in self.source_map:
                fmt = "QGIS_PROJECT" if r.source_path == QGIS_PROJECT_SOURCE_ID else r.source_format
                self.source_map[r.source_name] = DataSourceItem(r.source_name, r.source_path, fmt)

        self.topo_source_combo.clear()
        if self.source_map:
            for name in self.source_map.keys():
                self.topo_source_combo.addItem(name)
            self.btn_gen_rules.setEnabled(True)
        else:
            self.topo_source_combo.addItem("(No sources available)")
            self.btn_gen_rules.setEnabled(False)

    def _selected_audit_records(self) -> List[AuditRecord]:
        if self.topo_batch_cb.isChecked():
            return list(self.audit_records)
        sel = self.topo_source_combo.currentText()
        return [r for r in self.audit_records if r.source_name == sel]

    def _generate_rules_from_audit(self):
        rows = self._selected_audit_records()
        if not rows:
            QtWidgets.QMessageBox.warning(self, "Warning", "No spatial layers available from Tab 1.")
            return
        layers_info = [
            {"layer_name": r.layer_name, "geom_category": r.geom_category, "geom_type": r.geom_type}
            for r in rows
        ]
        new_rules = RuleRegistry.generate_default_rules(layers_info)
        existing = {(r.rule_type, r.target_layer, r.reference_layer) for r in self.topology_rules}
        added = 0
        for rule in new_rules:
            key = (rule.rule_type, rule.target_layer, rule.reference_layer)
            if key not in existing:
                self.topology_rules.append(rule)
                existing.add(key)
                added += 1
        self._refresh_rule_table()
        self.topo_status_lbl.setText(f"Auto-generated {added} topology rule(s).")

    def _build_rule_dialog_layers_meta(self, rows: List[AuditRecord]) -> Dict[str, dict]:
        """Build layers_metadata for Add/EditRuleDialog including detected ValueMap & Schema Template domains."""
        # Pre-index domains from loaded Tab 1 Schema Template (if any)
        tpl_domains_by_layer: Dict[str, Dict[str, dict]] = {}
        if self._schema_template:
            sel_map = self._schema_layer_selection or {}
            for lspec in self._schema_template.get("layers", []):
                lname = str(lspec.get("layer_name", "")).strip()
                if not lname:
                    continue
                target_names = [lname.lower()]
                paired = sel_map.get(lname)
                if paired:
                    target_names.append(paired.lower())
                f_doms: Dict[str, dict] = {}
                for fspec in lspec.get("fields", []):
                    fn = str(fspec.get("name", "")).strip()
                    vals = fspec.get("allowed_values")
                    if fn and isinstance(vals, list) and vals:
                        f_doms[fn.lower()] = {
                            "values": [str(v).strip() for v in vals if str(v).strip()],
                            "labels": dict(fspec.get("domain_labels") or {}),
                        }
                if f_doms:
                    for tn in target_names:
                        tpl_domains_by_layer.setdefault(tn, {}).update(f_doms)

        meta: Dict[str, dict] = {}
        for r in rows:
            doms: Dict[str, dict] = {}
            # 1. Layer's own QGIS ValueMap / GDB / GPKG coded-value domains
            for f in (r.fields_info or []):
                fn = str(f.get("name", "")).strip()
                if fn and f.get("domain_values"):
                    doms[fn.lower()] = {
                        "values": list(f["domain_values"]),
                        "labels": dict(f.get("domain_labels") or {}),
                    }
            # 2. Merge / supplement from Tab 1 Schema Template (if loaded)
            for fn_low, dinfo in tpl_domains_by_layer.get(r.layer_name.lower(), {}).items():
                if fn_low not in doms:
                    doms[fn_low] = dinfo

            meta[r.layer_name] = {
                "geom_type": r.geom_type,
                "category": r.geom_category,
                "fields": [f.get("name", "") for f in (r.fields_info or []) if f.get("name")],
                "domains": doms,
            }
        return meta

    def _open_add_rule_dialog(self):
        rows = self._selected_audit_records()
        if not rows:
            QtWidgets.QMessageBox.warning(self, "Warning", "Run Tab 1 Audit first to populate available layers.")
            return
        meta = self._build_rule_dialog_layers_meta(rows)
        dlg = AddRuleDialog(meta, self)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            new_rules = dlg.get_rules(start_index=len(self.topology_rules) + 1)
            existing = {(r.rule_type, r.target_layer, r.reference_layer) for r in self.topology_rules}
            added = 0
            skipped = 0
            for rule in new_rules:
                key = (rule.rule_type, rule.target_layer, rule.reference_layer)
                if key not in existing:
                    rule.rule_id = f"R_{len(self.topology_rules) + 1:03d}"
                    self.topology_rules.append(rule)
                    existing.add(key)
                    added += 1
                else:
                    skipped += 1
            self._refresh_rule_table()
            if skipped:
                self.topo_status_lbl.setText(f"Added {added} rule(s) ({skipped} duplicate skipped).")
            else:
                self.topo_status_lbl.setText(f"Added {added} topology rule(s).")

    def _on_rule_row_double_clicked(self, row: int, col: int):
        if col == 0:
            return
        self._open_edit_rule_dialog(row)

    def _open_edit_rule_dialog(self, row: Optional[int] = None):
        if row is None:
            selected_rows = sorted({idx.row() for idx in self.rule_table.selectedIndexes()})
            if not selected_rows:
                QtWidgets.QMessageBox.information(
                    self, "Edit Rule", "Select a topology rule row first (or double-click any rule row to edit)."
                )
                return
            row = selected_rows[0]

        if row < 0 or row >= len(self.topology_rules):
            return

        rule = self.topology_rules[row]
        rows = self._selected_audit_records()
        meta = self._build_rule_dialog_layers_meta(rows)
        dlg = EditRuleDialog(rule, meta, self)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            dlg.apply_to_rule()
            self._refresh_rule_table()
            if 0 <= row < self.rule_table.rowCount():
                self.rule_table.selectRow(row)
            self.topo_status_lbl.setText(
                f"Updated rule {rule.rule_id} ({rule.target_layer} — {rule.rule_type}, tol={rule.tolerance:.4f} m)."
            )

    def _delete_selected_rule(self):
        rows = sorted({idx.row() for idx in self.rule_table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.topology_rules):
                self.topology_rules.pop(r)
        self._refresh_rule_table()

    def _clear_all_rules(self):
        self.topology_rules.clear()
        self._rule_results.clear()
        self._refresh_rule_table()

    def _clear_topology_errors(self):
        """Clear all accumulated topology errors, KPI counters, rule result badges, and map preview."""
        self.topology_errors.clear()
        self._filtered_errors.clear()
        self._map_selected_error_ids.clear()
        self.topology_stats.clear()
        self._rule_results.clear()
        self.error_table.setSortingEnabled(False)
        self.error_table.setRowCount(0)
        self.error_table.setSortingEnabled(True)
        self._sync_error_filters(reset=True)
        self.card_err_total.value_label.setText("0")
        self.card_err_crit.value_label.setText("0")
        self.card_err_warn.value_label.setText("0")
        self.btn_preview_map.setEnabled(False)
        self.btn_topo_gpkg.setEnabled(False)
        self.btn_topo_xlsx.setEnabled(False)
        self.btn_topo_csv.setEnabled(False)
        self.preview_mgr.clear_preview_layers()
        self._refresh_rule_table()
        self.topo_status_lbl.setText("Cleared all topology errors and rule results.")

    @staticmethod
    def _format_rule_duration(sec: float) -> str:
        if sec >= 60.0:
            mins = int(sec // 60)
            rem = int(round(sec % 60))
            return f"{mins}m {rem}s"
        return f"{sec:.1f}s"

    def _set_rules_checked(self, mode: str, selected_rows: Optional[List[int]] = None):
        sel_set = set(selected_rows or [])
        for idx, rule in enumerate(self.topology_rules):
            if mode == "all":
                rule.enabled = True
            elif mode == "none":
                rule.enabled = False
            elif mode == "only_selected":
                rule.enabled = idx in sel_set
        self._refresh_rule_table()

    def _on_rule_context_menu(self, pos: QtCore.QPoint):
        """Right-click menu on Topology Rules table for incremental 1-by-1 big-data QC."""
        idx = self.rule_table.indexAt(pos)
        if idx.isValid() and not self.rule_table.selectionModel().isRowSelected(idx.row(), QtCore.QModelIndex()):
            self.rule_table.selectRow(idx.row())

        selected_rows = sorted({i.row() for i in self.rule_table.selectedIndexes()})
        selected_rules = [self.topology_rules[r] for r in selected_rows if 0 <= r < len(self.topology_rules)]

        menu = QtWidgets.QMenu(self)
        if selected_rules:
            run_label = (
                f"Run This Rule Only ({selected_rules[0].rule_id})"
                if len(selected_rules) == 1
                else f"Run Selected {len(selected_rules)} Rule(s) Only"
            )
            act_run_sel = menu.addAction(run_label)
            act_run_sel.setEnabled(self.btn_run_topo.isEnabled())
            act_run_sel.triggered.connect(lambda: self.start_topology_validation(rules_override=selected_rules))

            if len(selected_rules) == 1:
                act_edit = menu.addAction("Edit Rule...")
                act_edit.triggered.connect(lambda: self._open_edit_rule_dialog(selected_rows[0]))

            menu.addSeparator()
            act_only = menu.addAction("Check Only Selected")
            act_only.triggered.connect(lambda: self._set_rules_checked("only_selected", selected_rows))

        act_all = menu.addAction("Check All Rules")
        act_all.setEnabled(bool(self.topology_rules))
        act_all.triggered.connect(lambda: self._set_rules_checked("all"))

        act_none = menu.addAction("Uncheck All Rules")
        act_none.setEnabled(bool(self.topology_rules))
        act_none.triggered.connect(lambda: self._set_rules_checked("none"))

        if selected_rules:
            menu.addSeparator()
            act_del = menu.addAction(f"Delete Selected Rule(s) ({len(selected_rules)})")
            act_del.triggered.connect(self._delete_selected_rule)

        menu.exec(self.rule_table.viewport().mapToGlobal(pos))

    def _refresh_rule_table(self):
        pal = get_theme_palette(self)
        self.rule_table.setRowCount(len(self.topology_rules))
        for idx, rule in enumerate(self.topology_rules):
            w = QtWidgets.QWidget()
            hl = QtWidgets.QHBoxLayout(w)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(QtCore.Qt.AlignCenter)
            cb = QtWidgets.QCheckBox()
            cb.setChecked(rule.enabled)
            cb.stateChanged.connect(lambda state, r=rule: setattr(r, "enabled", state == QtCore.Qt.Checked))
            hl.addWidget(cb)
            self.rule_table.setCellWidget(idx, 0, w)

            self.rule_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(rule.rule_id))
            self.rule_table.setItem(idx, 2, QtWidgets.QTableWidgetItem(rule.target_layer))
            self.rule_table.setItem(idx, 3, QtWidgets.QTableWidgetItem(rule.rule_type))
            self.rule_table.setItem(idx, 4, QtWidgets.QTableWidgetItem(rule.reference_layer or "-"))
            self.rule_table.setItem(idx, 5, QtWidgets.QTableWidgetItem(f"{rule.tolerance:.4f}"))

            sev_item = QtWidgets.QTableWidgetItem(rule.severity)
            sev_item.setTextAlignment(QtCore.Qt.AlignCenter)
            if rule.severity == "CRITICAL":
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_crit"])))
            elif rule.severity == "WARNING":
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_warn"])))
            self.rule_table.setItem(idx, 6, sev_item)

            params_txt = ", ".join(f"{k}={v}" for k, v in (rule.params or {}).items()) or "-"
            p_item = QtWidgets.QTableWidgetItem(params_txt)
            p_item.setToolTip(params_txt)
            self.rule_table.setItem(idx, 7, p_item)

            rkey = (rule.target_layer, rule.rule_type, rule.reference_layer or "")
            res_info = self._rule_results.get(rkey)
            if res_info is None:
                res_item = QtWidgets.QTableWidgetItem("Pending")
                res_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["subtle_text"])))
            else:
                cnt = int(res_info.get("errors", 0))
                dur_txt = self._format_rule_duration(float(res_info.get("duration_sec", 0.0)))
                st = str(res_info.get("status", "OK"))
                if st == "FAILED":
                    res_item = QtWidgets.QTableWidgetItem("Failed (Log)")
                    res_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_crit"])))
                elif st == "CANCELLED":
                    res_item = QtWidgets.QTableWidgetItem(f"Stopped ({dur_txt})")
                    res_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_warn"])))
                elif cnt == 0:
                    res_item = QtWidgets.QTableWidgetItem(f"0 err ({dur_txt})")
                    res_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_ok"])))
                else:
                    res_item = QtWidgets.QTableWidgetItem(f"{cnt:,} err ({dur_txt})")
                    color_key = "status_crit" if rule.severity == "CRITICAL" else "status_warn"
                    res_item.setForeground(QtGui.QBrush(QtGui.QColor(pal[color_key])))
            res_item.setTextAlignment(QtCore.Qt.AlignCenter)
            self.rule_table.setItem(idx, 8, res_item)

        self._autofit_table_columns(
            self.rule_table,
            fixed_widths={0: 36},
            min_widths={1: 54, 2: 110, 3: 150, 4: 80, 5: 68, 6: 76, 7: 110, 8: 100},
            max_width=420,
        )

    def _save_rules_json(self):
        if not self.topology_rules:
            return
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save Rule Template", "topoaudit_rules.json", "JSON (*.json)")
        if fp:
            save_rules_to_json(self.topology_rules, fp)

    def _load_rules_json(self):
        fp, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load Rule Template", "", "JSON (*.json)")
        if fp:
            self.topology_rules = load_rules_from_json(fp)
            self._refresh_rule_table()

    @staticmethod
    def _emitted_error_types_for_rule(rule_code: str) -> set:
        """Return all TopologyError.rule_type strings that a configured rule_code may emit."""
        types = {rule_code}
        extra_map = {
            "OGC_VALIDITY": {"OGC_INVALID_GEOMETRY", "GEOMETRI_KOSONG"},
            "DUPLICATE_VERTICES": {"DUPLICATE_VERTEX"},
            "MUST_NOT_OVERLAP": {"POLYGON_OVERLAP"},
            "POLYGON_GAPS": {"POLYGON_GAP"},
            "MUST_NOT_HAVE_DANGLES": {"LINE_DANGLE"},
            "LINE_MUST_NOT_INTERSECT": {"LINE_INTERSECTION"},
            "LINE_MUST_NOT_OVERLAP": {"LINE_OVERLAP"},
            "POINT_DUPLICATES": {"POINT_DUPLICATE"},
        }
        types.update(extra_map.get(rule_code, set()))
        for meta in RuleRegistry.all_metadata():
            if meta.code == rule_code:
                types.update(meta.aliases or ())
                break
        return types

    def start_topology_validation(self, rules_override: Optional[List[TopologyRule]] = None):
        rules_to_run = list(rules_override) if rules_override is not None else [r for r in self.topology_rules if r.enabled]
        if not rules_to_run:
            QtWidgets.QMessageBox.warning(self, "Warning", "No enabled topology rules to run.")
            return

        if self.topo_batch_cb.isChecked():
            targets = list(self.source_map.values())
        else:
            sel = self.source_map.get(self.topo_source_combo.currentText())
            targets = [sel] if sel else []

        if not targets:
            QtWidgets.QMessageBox.warning(self, "Warning", "Please select a valid target data source.")
            return

        self._pending_run_rules = list(rules_to_run)
        self._pending_merge = bool(self.keep_results_cb.isChecked() and self.topology_errors)

        if not self._pending_merge:
            self.topology_errors.clear()
            self._rule_results.clear()
            self.error_table.setSortingEnabled(False)
            self.error_table.setRowCount(0)
            self._sync_error_filters(reset=True)
            self.card_err_total.value_label.setText("0")
            self.card_err_crit.value_label.setText("0")
            self.card_err_warn.value_label.setText("0")

        self.btn_run_topo.setEnabled(False)
        self.btn_cancel_topo.setEnabled(True)
        self.btn_preview_map.setEnabled(False)
        self.btn_topo_gpkg.setEnabled(False)
        self.btn_topo_xlsx.setEnabled(False)
        self.btn_topo_csv.setEnabled(False)
        self.topo_progress.setVisible(True)
        self.topo_progress.setValue(0)
        self._cancel_sync = False

        has_qgis_project = any(t.source_format == "QGIS_PROJECT" for t in targets)
        if has_qgis_project:
            self._last_ui_pump = time.monotonic()
            errors, stats = run_topology_validation(
                targets,
                rules_to_run,
                on_progress=self._on_topo_progress_sync,
                on_log=lambda m: self.topo_status_lbl.setText(m),
                cancel_check=self._check_cancel_sync,
            )
            self._on_topo_finished(errors, stats)
        else:
            self.topo_worker = TopologyWorker(targets, rules_to_run)
            self.topo_worker.progress.connect(self._on_topo_progress)
            self.topo_worker.log_msg.connect(lambda m: self.topo_status_lbl.setText(m))
            self.topo_worker.finished.connect(self._on_topo_finished)
            self.topo_worker.failed.connect(self._on_topo_failed)
            self.topo_worker.start()

    def cancel_topology_validation(self):
        self._cancel_sync = True
        if self.topo_worker and self.topo_worker.isRunning():
            self.topo_worker.cancel()
        self.btn_cancel_topo.setEnabled(False)
        self.topo_status_lbl.setText("Cancelling validation...")

    def _check_cancel_sync(self) -> bool:
        """Throttled UI event pump (~6 Hz) so main-thread validation stays responsive and Stop works immediately."""
        now = time.monotonic()
        if now - self._last_ui_pump >= 0.15:
            self._last_ui_pump = now
            QtWidgets.QApplication.processEvents()
        return self._cancel_sync

    def _on_topo_progress_sync(self, current: int, total: int, msg: str):
        self._on_topo_progress(current, total, msg)
        self._last_ui_pump = time.monotonic()
        QtWidgets.QApplication.processEvents()

    def _on_topo_progress(self, current: int, total: int, msg: str):
        self.topo_progress.setValue(int((current / max(1, total)) * 100))
        self.topo_status_lbl.setText(msg)

    def _populate_error_table(self, display_errors: List[TopologyError], autofit: bool = False):
        """Render a bounded slice of TopologyErrors into error_table quickly (< 80 ms even for 300k+ errors)."""
        pal = get_theme_palette(self)
        crit_brush = QtGui.QBrush(QtGui.QColor(pal["status_crit"]))
        warn_brush = QtGui.QBrush(QtGui.QColor(pal["status_warn"]))
        ok_brush = QtGui.QBrush(QtGui.QColor(pal["status_ok"]))
        exc_brush = QtGui.QBrush(QtGui.QColor(pal["status_exception"]))
        open_brush = QtGui.QBrush(QtGui.QColor(pal["status_open"]))
        center_align = QtCore.Qt.AlignCenter
        user_role = QtCore.Qt.UserRole

        slice_errs = display_errors[:self._max_display_rows]
        self.error_table.setUpdatesEnabled(False)
        self.error_table.setSortingEnabled(False)
        try:
            self.error_table.setRowCount(len(slice_errs))
            for idx, err in enumerate(slice_errs):
                no_item = NumericItem(idx + 1)
                no_item.setTextAlignment(center_align)
                no_item.setData(user_role, err)
                self.error_table.setItem(idx, 0, no_item)
                self.error_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(err.layer_name))

                fid_txt = str(err.feature_id) if err.ref_feature_id is None else f"{err.feature_id} & {err.ref_feature_id}"
                self.error_table.setItem(idx, 2, QtWidgets.QTableWidgetItem(fid_txt))
                self.error_table.setItem(idx, 3, QtWidgets.QTableWidgetItem(err.rule_type))

                sev_item = QtWidgets.QTableWidgetItem(err.severity)
                sev_item.setTextAlignment(center_align)
                if err.severity == "CRITICAL":
                    sev_item.setForeground(crit_brush)
                elif err.severity == "WARNING":
                    sev_item.setForeground(warn_brush)
                self.error_table.setItem(idx, 4, sev_item)

                self.error_table.setItem(idx, 5, QtWidgets.QTableWidgetItem(err.geom_type))
                desc_item = QtWidgets.QTableWidgetItem(err.description)
                desc_item.setToolTip(err.description)
                self.error_table.setItem(idx, 6, desc_item)

                st_item = QtWidgets.QTableWidgetItem(err.status)
                st_item.setTextAlignment(center_align)
                if err.status == "FIXED":
                    st_item.setForeground(ok_brush)
                elif err.status == "EXCEPTION":
                    st_item.setForeground(exc_brush)
                else:
                    st_item.setForeground(open_brush)
                self.error_table.setItem(idx, 7, st_item)
        finally:
            self.error_table.setSortingEnabled(True)
            self.error_table.setUpdatesEnabled(True)

        if autofit:
            self._autofit_table_columns(
                self.error_table,
                fixed_widths={0: 44},
                min_widths={1: 100, 2: 68, 3: 150, 4: 74, 5: 72, 6: 220, 7: 78},
                max_width=640,
            )

    def _on_topo_finished(self, errors: List[TopologyError], stats: Dict[str, int]):
        # Update per-rule Result badges from runner timings
        timings = list(stats.get("rule_timings") or [])
        ref_by_pair = {(r.target_layer, r.rule_type): (r.reference_layer or "") for r in self._pending_run_rules}
        for t_info in timings:
            lyr = str(t_info.get("layer", ""))
            rtype = str(t_info.get("rule_type", ""))
            rkey = (lyr, rtype, ref_by_pair.get((lyr, rtype), ""))
            self._rule_results[rkey] = {
                "errors": int(t_info.get("errors", 0)),
                "duration_sec": float(t_info.get("duration_sec", 0.0)),
                "status": str(t_info.get("status", "OK")),
            }

        # Incremental merge: replace only errors belonging to re-run (layer, rule) pairs
        if self._pending_merge and self._pending_run_rules:
            rerun_error_keys = set()
            for r in self._pending_run_rules:
                for etype in self._emitted_error_types_for_rule(r.rule_type):
                    rerun_error_keys.add((r.target_layer, etype))
            kept_errors = [
                e for e in self.topology_errors
                if (e.layer_name, e.rule_type) not in rerun_error_keys
            ]
            merged_errors = kept_errors + list(errors)
            prev_timings = list(self.topology_stats.get("rule_timings") or [])
            rerun_rule_pairs = {(r.target_layer, r.rule_type) for r in self._pending_run_rules}
            kept_timings = [
                t for t in prev_timings
                if (str(t.get("layer", "")), str(t.get("rule_type", ""))) not in rerun_rule_pairs
            ]
            merged_stats = {
                "total_errors": len(merged_errors),
                "critical_errors": sum(1 for e in merged_errors if e.severity == "CRITICAL"),
                "warning_errors": sum(1 for e in merged_errors if e.severity == "WARNING"),
                "info_errors": sum(1 for e in merged_errors if e.severity not in ("CRITICAL", "WARNING")),
                "duration_sec": float(stats.get("duration_sec", 0.0)),
                "rule_timings": kept_timings + timings,
            }
            errors = merged_errors
            stats = merged_stats

        self._pending_merge = False
        self._map_selected_error_ids.clear()
        self.topology_errors = errors
        self.topology_stats = stats
        self._refresh_rule_table()
        self._sync_error_filters(reset=False, autofit=True)

        self.card_err_total.value_label.setText(f"{stats.get('total_errors', 0):,}")
        self.card_err_crit.value_label.setText(f"{stats.get('critical_errors', 0):,}")
        self.card_err_warn.value_label.setText(f"{stats.get('warning_errors', 0):,}")

        self.btn_run_topo.setEnabled(True)
        self.btn_cancel_topo.setEnabled(False)
        self.topo_progress.setVisible(False)
        has_err = len(errors) > 0
        self.btn_preview_map.setEnabled(has_err)
        self.btn_topo_gpkg.setEnabled(has_err)
        self.btn_topo_xlsx.setEnabled(has_err and HAS_OPENPYXL)
        self.btn_topo_csv.setEnabled(has_err)

        # Automatically preview errors on the QGIS Map Canvas!
        if has_err and self.iface is not None:
            added_layers = self.preview_mgr.render_errors(errors)
            self.topo_status_lbl.setText(
                f"Found {len(errors):,} error(s) — rendered {added_layers} preview layer(s) on Map Canvas. Click a row to zoom."
            )
        else:
            self.topo_status_lbl.setText(f"Validation complete. Total errors: {len(errors):,}.")

    def _on_topo_failed(self, err_msg: str):
        self.btn_run_topo.setEnabled(True)
        self.btn_cancel_topo.setEnabled(False)
        self.topo_progress.setVisible(False)
        self.topo_status_lbl.setText(f"Validation failed: {err_msg}")
        QtWidgets.QMessageBox.critical(self, "Topology Error", err_msg)

    def _refresh_open_preview_on_map(self) -> int:
        """Render only OPEN errors on Map Canvas (hides FIXED & EXCEPTION markers automatically)."""
        if self.iface is None:
            return 0
        open_errors = [e for e in self.topology_errors if e.status == "OPEN"]
        return self.preview_mgr.render_errors(open_errors)

    def _render_preview_on_map(self):
        if self.topology_errors:
            n = self._refresh_open_preview_on_map()
            open_cnt = sum(1 for e in self.topology_errors if e.status == "OPEN")
            self.topo_status_lbl.setText(
                f"Rendered {open_cnt:,} open error(s) across {n} preview layer(s) under 'TopoAudit Errors'."
            )

    def _on_error_row_clicked(self, row: int, _col: int):
        item = self.error_table.item(row, 0)
        if not item:
            return
        err: Optional[TopologyError] = item.data(QtCore.Qt.UserRole)
        if err:
            # User clicked directly in the table -> table selection becomes authoritative
            if not self.err_selected_only_cb.isChecked():
                self._map_selected_error_ids.clear()
            self._syncing_map_selection = True
            try:
                self.preview_mgr.select_error_feature(err)
                self.preview_mgr.zoom_and_flash(err)
            finally:
                self._syncing_map_selection = False

    def _on_canvas_selection_changed(self, layer):
        """Bidirectional sync (Preview Error Layer -> Error Table) for Error_Point / Error_Line / Error_Polygon."""
        if self._syncing_map_selection or not self.topology_errors or layer is None:
            return
        if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
            return
        # Strictly sync ONLY TopoAudit preview layers (never interfere when user selects/edits source layers)
        if not bool(layer.customProperty("topoaudit_error_layer")):
            return

        sel_ids = layer.selectedFeatureIds()
        if not sel_ids:
            # Check if any other preview error layer still has selected features
            project = QgsProject.instance()
            other_has_sel = False
            if project:
                for other_lyr in project.mapLayers().values():
                    if (
                        other_lyr is not layer
                        and isinstance(other_lyr, QgsVectorLayer)
                        and other_lyr.customProperty("topoaudit_error_layer")
                        and other_lyr.selectedFeatureCount() > 0
                    ):
                        other_has_sel = True
                        break
            if not other_has_sel:
                self._syncing_map_selection = True
                try:
                    self._map_selected_error_ids.clear()
                    self.error_table.clearSelection()
                    if self.err_selected_only_cb.isChecked():
                        self._sync_error_filters(reset=False)
                    self.topo_status_lbl.setText("Map selection cleared.")
                finally:
                    self._syncing_map_selection = False
            return

        selected_keys = set()
        for feat in layer.selectedFeatures():
            selected_keys.add((
                str(feat["layer_name"] or ""),
                str(feat["rule_type"] or ""),
                str(feat["fid_a"] or ""),
                str(feat["fid_b"] or ""),
            ))
        if not selected_keys:
            return

        matched_errs: List[TopologyError] = []
        for err in self.topology_errors:
            if err.status != "OPEN":
                continue
            err_key = (
                err.layer_name,
                err.rule_type,
                str(err.feature_id),
                str(err.ref_feature_id) if err.ref_feature_id is not None else "",
            )
            if err_key in selected_keys:
                matched_errs.append(err)

        if not matched_errs:
            return

        self._map_selected_error_ids = {id(e) for e in matched_errs}
        selected_only_active = self.err_selected_only_cb.isChecked()

        # Clear stale table selection BEFORE re-syncing so old selected rows never bleed into Selected Only!
        self.error_table.clearSelection()

        # If Selected Only is checked, refresh table directly to show ONLY the matched errors (even beyond 5k cap!)
        if selected_only_active:
            self._sync_error_filters(reset=False)

        matching_rows: List[int] = []
        for r in range(self.error_table.rowCount()):
            item = self.error_table.item(r, 0)
            err_obj = item.data(QtCore.Qt.UserRole) if item else None
            if err_obj is not None and id(err_obj) in self._map_selected_error_ids:
                matching_rows.append(r)

        filter_adjusted = False
        if not matching_rows and not selected_only_active:
            # Either hidden by Layer/Rule/Severity/Geom filter OR beyond display cap:
            # bring matched errors directly into view by enabling Selected filter cleanly!
            self._syncing_err_filters = True
            try:
                self.err_layer_filter.setCurrentIndex(0)
                self.err_rule_filter.setCurrentIndex(0)
                self.err_sev_filter.setCurrentIndex(0)
                self.err_geom_filter.setCurrentIndex(0)
            finally:
                self._syncing_err_filters = False
            self._sync_error_filters(reset=False)
            for r in range(self.error_table.rowCount()):
                item = self.error_table.item(r, 0)
                err_obj = item.data(QtCore.Qt.UserRole) if item else None
                if err_obj is not None and id(err_obj) in self._map_selected_error_ids:
                    matching_rows.append(r)
            if not matching_rows:
                # Matched errors sit beyond the 5,000-row table slice -> populate them directly
                self._populate_error_table(matched_errs, autofit=False)
                matching_rows = list(range(self.error_table.rowCount()))
            filter_adjusted = True

        if not matching_rows:
            return

        self._syncing_map_selection = True
        try:
            sel_model = self.error_table.selectionModel()
            sel_model.clearSelection()
            sel_flags = (
                QtCore.QItemSelectionModel.SelectionFlag.Select
                | QtCore.QItemSelectionModel.SelectionFlag.Rows
            )
            for r in matching_rows:
                sel_model.select(self.error_table.model().index(r, 0), sel_flags)
            first_item = self.error_table.item(matching_rows[0], 0)
            if first_item is not None:
                self.error_table.scrollToItem(
                    first_item,
                    QtWidgets.QAbstractItemView.ScrollHint.PositionAtCenter,
                )
            suffix = " (filter adjusted)" if filter_adjusted else ""
            self.topo_status_lbl.setText(
                f"Map selection synced: {len(matched_errs):,} matching error(s) from '{layer.name()}'{suffix}."
            )
        finally:
            self._syncing_map_selection = False

    def _style_status_item(self, item: QtWidgets.QTableWidgetItem, status: str):
        pal = get_theme_palette(self)
        item.setText(status)
        if status == "FIXED":
            item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_ok"])))
        elif status == "EXCEPTION":
            item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_exception"])))
        else:
            item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_open"])))

    def _selected_error_rows(self) -> List[tuple]:
        """Return list of (row_index, TopologyError) for currently selected visible rows."""
        rows = sorted({idx.row() for idx in self.error_table.selectedIndexes()})
        result = []
        for r in rows:
            if self.error_table.isRowHidden(r):
                continue
            item = self.error_table.item(r, 0)
            if item is None:
                continue
            err: Optional[TopologyError] = item.data(QtCore.Qt.UserRole)
            if err is not None:
                result.append((r, err))
        return result

    @staticmethod
    def _feature_label_hint(layer, raw_fid) -> str:
        """Return 'FID 10020 (NAMOBJ)' if a descriptive name attribute exists, else 'FID 10020'."""
        base = f"FID {raw_fid}"
        if layer is None:
            return base
        try:
            fid_int = int(raw_fid)
            feat = layer.getFeature(fid_int)
            if not feat.isValid():
                return base
            for cand in ("namobj", "name", "nama", "label", "remark"):
                for fld in layer.fields():
                    if fld.name().lower() == cand:
                        val = feat[fld.name()]
                        if val is not None and str(val).strip() and str(val).strip().lower() != "null":
                            txt = str(val).strip()
                            if len(txt) > 22:
                                txt = txt[:20] + ".."
                            return f"{base} ({txt})"
        except Exception as exc:
            _ = exc
        return base

    def _highlight_feature_on_map(self, layer_name: str, raw_fid, color_hex: str = "#06B6D4"):
        """Select and flash a specific feature on Map Canvas (used when hovering FID A / FID B menu items)."""
        lyr = resolve_project_layer(layer_name)
        if lyr is None:
            return
        try:
            fid_int = int(raw_fid)
        except (ValueError, TypeError):
            return
        self._syncing_map_selection = True
        try:
            lyr.selectByIds([fid_int])
        finally:
            self._syncing_map_selection = False
        if self.iface and self.iface.mapCanvas():
            canvas = self.iface.mapCanvas()
            feat = lyr.getFeature(fid_int)
            if feat.isValid() and feat.hasGeometry() and not feat.geometry().isEmpty():
                try:
                    canvas.flashGeometries(
                        [feat.geometry()],
                        lyr.crs(),
                        QtGui.QColor(color_hex),
                        QtGui.QColor(color_hex),
                        flashes=2,
                        duration=300,
                    )
                except Exception as exc:
                    _ = exc

    def _on_error_context_menu(self, pos: QtCore.QPoint):
        """Show dynamic right-click menu with navigation, rule-specific repairs, and exception toggles."""
        idx = self.error_table.indexAt(pos)
        if not idx.isValid():
            return

        # If right-clicked row isn't part of current selection, select it
        if not self.error_table.selectionModel().isRowSelected(idx.row(), QtCore.QModelIndex()):
            self.error_table.selectRow(idx.row())

        selected = self._selected_error_rows()
        if not selected:
            return

        first_row, first_err = selected[0]
        errs = [e for _, e in selected]
        menu = QtWidgets.QMenu(self)

        is_single_pair = len(errs) == 1 and first_err.ref_feature_id is not None
        live_lyr = resolve_project_layer(first_err.layer_name) if is_single_pair else None
        lbl_a = self._feature_label_hint(live_lyr, first_err.feature_id) if is_single_pair else ""
        lbl_b = self._feature_label_hint(live_lyr, first_err.ref_feature_id) if is_single_pair else ""

        last_hover = {"key": None}

        def _hover_fid(raw_fid, color_hex: str):
            key = (first_err.layer_name, str(raw_fid))
            if last_hover["key"] == key:
                return
            last_hover["key"] = key
            self._highlight_feature_on_map(first_err.layer_name, raw_fid, color_hex)

        # Navigation actions
        act_zoom = menu.addAction("Zoom & Flash to Error")
        act_zoom.triggered.connect(lambda: self.preview_mgr.zoom_and_flash(first_err))

        if is_single_pair:
            act_sel_a = menu.addAction(f"Select {lbl_a} [A] on Map")
            act_sel_a.hovered.connect(lambda: _hover_fid(first_err.feature_id, "#06B6D4"))
            act_sel_a.triggered.connect(
                lambda: self._highlight_feature_on_map(first_err.layer_name, first_err.feature_id, "#06B6D4")
            )
            act_sel_b = menu.addAction(f"Select {lbl_b} [B] on Map")
            act_sel_b.hovered.connect(lambda: _hover_fid(first_err.ref_feature_id, "#F97316"))
            act_sel_b.triggered.connect(
                lambda: self._highlight_feature_on_map(first_err.layer_name, first_err.ref_feature_id, "#F97316")
            )
            act_sel_both = menu.addAction("Select Both (A & B) on Map")
            act_sel_both.triggered.connect(lambda: self._select_error_features_on_map(errs))
        else:
            act_sel = menu.addAction(f"Select Feature(s) on Map ({len(errs)} row(s))")
            act_sel.triggered.connect(lambda: self._select_error_features_on_map(errs))

        menu.addSeparator()

        # Rule-specific interactive repair actions (only when all selected rows share same layer & rule_type)
        same_layer = len({e.layer_name for e in errs}) == 1
        same_rule = len({e.rule_type for e in errs}) == 1
        open_errs = [e for e in errs if e.status != "FIXED"]

        a_actions = {"fix_merge_keep_a", "fix_subtract_a", "fix_subtract_line_a", "fix_delete_dup_b"}
        b_actions = {"fix_merge_keep_b", "fix_subtract_b", "fix_subtract_line_b", "fix_delete_dup_a"}

        if same_layer and same_rule and open_errs:
            fixes = get_available_fixes(first_err.rule_type)
            if fixes:
                prefix = f"Fix ({len(open_errs)}): " if len(open_errs) > 1 else "Fix: "
                for fix in fixes:
                    label = fix.label
                    if is_single_pair:
                        label = (
                            label.replace("FID A", lbl_a)
                            .replace("Feature A", lbl_a)
                            .replace("Line A", lbl_a)
                            .replace("FID B", lbl_b)
                            .replace("Feature B", lbl_b)
                            .replace("Line B", lbl_b)
                        )
                    act = menu.addAction(f"{prefix}{label}")
                    act.setToolTip(fix.tooltip)
                    if is_single_pair:
                        if fix.action_id in a_actions:
                            act.hovered.connect(lambda: _hover_fid(first_err.feature_id, "#06B6D4"))
                        elif fix.action_id in b_actions:
                            act.hovered.connect(lambda: _hover_fid(first_err.ref_feature_id, "#F97316"))
                    act.triggered.connect(
                        lambda _checked=False, f_id=fix.action_id, sel_rows=selected: self._run_interactive_fix(
                            sel_rows, f_id
                        )
                    )
            else:
                no_fix = menu.addAction("(Manual review — no automatic fix for this rule)")
                no_fix.setEnabled(False)
        elif not open_errs:
            done_act = menu.addAction("(Selected error(s) already FIXED)")
            done_act.setEnabled(False)
        else:
            mix_act = menu.addAction("(Select errors of the same Layer & Rule for batch fix)")
            mix_act.setEnabled(False)

        menu.addSeparator()

        # Exception / Restore actions
        if any(e.status != "EXCEPTION" for e in errs):
            act_exc = menu.addAction(f"Mark as Exception ({len(errs)} row(s))")
            act_exc.triggered.connect(lambda: self._set_errors_status(selected, "EXCEPTION"))
        if any(e.status != "OPEN" for e in errs):
            act_open = menu.addAction(f"Restore to Open ({len(errs)} row(s))")
            act_open.triggered.connect(lambda: self._set_errors_status(selected, "OPEN"))

        menu.exec(self.error_table.viewport().mapToGlobal(pos))

    def _select_error_features_on_map(self, errors: List[TopologyError]):
        by_layer: Dict[str, List[int]] = {}
        for err in errors:
            for raw_id in (err.feature_id, err.ref_feature_id):
                try:
                    if raw_id is not None:
                        by_layer.setdefault(err.layer_name, []).append(int(raw_id))
                except (ValueError, TypeError):
                    pass
        total_sel = 0
        for lyr_name, fids in by_layer.items():
            lyr = resolve_project_layer(lyr_name)
            if lyr is not None:
                lyr.selectByIds(list(set(fids)))
                total_sel += len(set(fids))
        if total_sel > 0:
            self.topo_status_lbl.setText(f"Selected {total_sel} feature(s) on QGIS Map Canvas.")
        else:
            self.topo_status_lbl.setText("Target layer is not loaded in active QGIS Project to select features.")

    def _run_interactive_fix(self, selected_rows: List[tuple], action_id: str):
        errs = [e for _, e in selected_rows if e.status != "FIXED"]
        if not errs:
            return

        # Infer tolerance / search_radius from matching configured rule if available
        tol = 0.001
        search_r = 50.0
        for r in self.topology_rules:
            if r.target_layer == errs[0].layer_name and r.enabled:
                tol = max(1e-6, float(r.tolerance))
                sr = float(r.params.get("search_radius", 0.0))
                if sr > 0.0:
                    search_r = sr
                break

        # Show live progress bar & enable Stop button during batch repair (especially for 1,000+ errors)
        self._cancel_sync = False
        self._last_ui_pump = time.monotonic()
        show_prog = len(errs) > 1
        if show_prog:
            self.btn_run_topo.setEnabled(False)
            self.btn_cancel_topo.setEnabled(True)
            self.topo_progress.setVisible(True)
            self.topo_progress.setValue(0)
            self.topo_status_lbl.setText(f"Starting batch repair for {len(errs):,} error(s)...")
            QtWidgets.QApplication.processEvents()

        def _on_fix_progress(cur: int, tot: int, msg: str):
            now = time.monotonic()
            if cur == tot or (now - self._last_ui_pump >= 0.15):
                self._last_ui_pump = now
                self.topo_progress.setValue(int((cur / max(1, tot)) * 100))
                self.topo_status_lbl.setText(msg)
                QtWidgets.QApplication.processEvents()

        try:
            fixed_cnt, failed_cnt, msgs = apply_fixes(
                errs,
                action_id,
                tolerance=tol,
                search_radius=search_r,
                on_progress=_on_fix_progress if show_prog else None,
                cancel_check=self._check_cancel_sync if show_prog else None,
            )
        finally:
            if show_prog:
                self.btn_run_topo.setEnabled(True)
                self.btn_cancel_topo.setEnabled(False)
                self.topo_progress.setVisible(False)

        # Feature-wide repairs resolve ALL sibling error rows for the same (layer, rule, FID)
        # (e.g. exploding a 2-part MUST_BE_SINGLE_PART feature clears both part error rows & map markers!)
        feature_wide_actions = {
            "fix_explode_singlepart",
            "fix_remove_dup_vertices",
            "fix_make_valid",
            "fix_delete_invalid",
            "fix_delete_empty",
            "fix_delete_overshoot",
            "fix_delete_short_line",
            "fix_delete_small_polygon",
            "fix_merge_into_neighbor",
        }
        if fixed_cnt > 0 and action_id in feature_wide_actions:
            fixed_keys = {
                (e.layer_name, e.rule_type, str(e.feature_id))
                for e in errs
                if e.status == "FIXED"
            }
            for row_idx in range(self.error_table.rowCount()):
                no_item = self.error_table.item(row_idx, 0)
                if no_item is None:
                    continue
                row_err: Optional[TopologyError] = no_item.data(QtCore.Qt.UserRole)
                if (
                    row_err is not None
                    and row_err.status != "FIXED"
                    and (row_err.layer_name, row_err.rule_type, str(row_err.feature_id)) in fixed_keys
                ):
                    row_err.status = "FIXED"
                    st_item = self.error_table.item(row_idx, 7)
                    if st_item is not None:
                        self._style_status_item(st_item, "FIXED")

        # Refresh Status cells in table for selected rows
        for row_idx, err in selected_rows:
            st_item = self.error_table.item(row_idx, 7)
            if st_item is not None:
                self._style_status_item(st_item, err.status)

        if fixed_cnt > 0:
            resolved_now = [e for e in errs if e.status == "FIXED"]
            if action_id in feature_wide_actions:
                fixed_keys = {
                    (e.layer_name, e.rule_type, str(e.feature_id))
                    for e in resolved_now
                }
                resolved_now = [
                    e for e in self.topology_errors
                    if e.status == "FIXED" and (e.layer_name, e.rule_type, str(e.feature_id)) in fixed_keys
                ]
            self._sync_error_filters(reset=False)
            self.preview_mgr.remove_error_features(resolved_now)
            open_rem = sum(1 for e in self.topology_errors if e.status == "OPEN")
            self.topo_status_lbl.setText(
                f"Repaired {fixed_cnt} error(s)"
                + (f" ({failed_cnt} skipped)" if failed_cnt else "")
                + f" — {open_rem:,} open remaining. Press Ctrl+Z in QGIS to Undo, or Save Layer Edits to commit."
            )
        else:
            reason = msgs[0] if msgs else "No changes were applied."
            self.topo_status_lbl.setText(f"Repair not applied: {reason}")
            QtWidgets.QMessageBox.warning(self, "Interactive Repair", reason)

    def _set_errors_status(self, selected_rows: List[tuple], new_status: str):
        changed_errs = []
        for row_idx, err in selected_rows:
            err.status = new_status
            changed_errs.append(err)
            st_item = self.error_table.item(row_idx, 7)
            if st_item is not None:
                self._style_status_item(st_item, new_status)
        self._sync_error_filters(reset=False)
        if new_status in ("FIXED", "EXCEPTION"):
            self.preview_mgr.remove_error_features(changed_errs)
        else:
            self._refresh_open_preview_on_map()
        open_rem = sum(1 for e in self.topology_errors if e.status == "OPEN")
        self.topo_status_lbl.setText(
            f"Updated {len(selected_rows)} error row(s) to '{new_status}' ({open_rem:,} open remaining on map)."
        )

    def _on_error_filter_changed(self):
        if self._syncing_err_filters:
            return
        self._sync_error_filters(reset=False)

    def _reset_error_filters(self):
        self._sync_error_filters(reset=True)

    def _sync_error_filters(self, reset: bool = False, autofit: bool = False):
        """
        High-performance single-pass 5-way cascading filter (Layers, Rules, Severity, Geom, Status)
        + Selected Only mode. Keeps 100% of errors in memory while rendering only the matching slice
        (capped at _max_display_rows) so filtering 300,000+ errors stays instantaneous (< 0.15s).
        """
        if self._syncing_err_filters:
            return
        self._syncing_err_filters = True
        try:
            if reset and hasattr(self, "err_selected_only_cb"):
                self.err_selected_only_cb.blockSignals(True)
                self.err_selected_only_cb.setChecked(False)
                self.err_selected_only_cb.blockSignals(False)
                self._map_selected_error_ids.clear()

            sel_layer = None if reset else self.err_layer_filter.currentData()
            sel_rule = None if reset else self.err_rule_filter.currentData()
            sel_sev = None if reset else self.err_sev_filter.currentData()
            sel_geom = None if reset else self.err_geom_filter.currentData()
            sel_status = None if reset else self.err_status_filter.currentData()
            sel_only = bool(hasattr(self, "err_selected_only_cb") and self.err_selected_only_cb.isChecked())

            # Single source of truth for Selected Only:
            # Prefer live map-synced IDs when set, otherwise current table selection (never union stale sets!)
            selected_err_ids = set()
            if sel_only:
                if self._map_selected_error_ids:
                    selected_err_ids = set(self._map_selected_error_ids)
                else:
                    for idx in self.error_table.selectedIndexes():
                        if idx.column() == 0:
                            it = self.error_table.item(idx.row(), 0)
                            if it is not None:
                                eo = it.data(QtCore.Qt.UserRole)
                                if eo is not None:
                                    selected_err_ids.add(id(eo))

            errs = self.topology_errors

            # Single-pass facet counting across all 5 dimensions (5x faster on 300k+ errors)
            c_layer: Dict[str, int] = {}
            c_rule: Dict[str, int] = {}
            c_sev: Dict[str, int] = {}
            c_geom: Dict[str, int] = {}
            c_status: Dict[str, int] = {}

            for e in errs:
                m_l = (sel_layer is None or e.layer_name == sel_layer)
                m_r = (sel_rule is None or e.rule_type == sel_rule)
                m_s = (sel_sev is None or e.severity == sel_sev)
                m_g = (sel_geom is None or e.geom_type == sel_geom)
                m_st = (sel_status is None or e.status == sel_status)

                if m_r and m_s and m_g and m_st:
                    v = e.layer_name or ""
                    c_layer[v] = c_layer.get(v, 0) + 1
                if m_l and m_s and m_g and m_st:
                    v = e.rule_type or ""
                    c_rule[v] = c_rule.get(v, 0) + 1
                if m_l and m_r and m_g and m_st:
                    v = e.severity or ""
                    c_sev[v] = c_sev.get(v, 0) + 1
                if m_l and m_r and m_s and m_st:
                    v = e.geom_type or ""
                    c_geom[v] = c_geom.get(v, 0) + 1
                if m_l and m_r and m_s and m_g:
                    v = e.status or ""
                    c_status[v] = c_status.get(v, 0) + 1

            def _repopulate(combo: QtWidgets.QComboBox, default_label: str, counts: Dict[str, int], current_val):
                combo.blockSignals(True)
                combo.clear()
                combo.addItem(default_label, None)
                for val in sorted(counts.keys()):
                    combo.addItem(f"{val} ({counts[val]:,})", val)
                if current_val is not None:
                    idx = combo.findData(current_val)
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                    else:
                        current_val = None
                        combo.setCurrentIndex(0)
                else:
                    combo.setCurrentIndex(0)
                combo.blockSignals(False)
                return current_val

            sel_layer = _repopulate(self.err_layer_filter, "All Layers", c_layer, sel_layer)
            sel_rule = _repopulate(self.err_rule_filter, "All Rules", c_rule, sel_rule)
            sel_sev = _repopulate(self.err_sev_filter, "All Severity", c_sev, sel_sev)
            sel_geom = _repopulate(self.err_geom_filter, "All Geom", c_geom, sel_geom)
            sel_status = _repopulate(self.err_status_filter, "All Status", c_status, sel_status)

            # Build exact filtered error list in pure Python (instant even on 300k+ items)
            filtered: List[TopologyError] = []
            for e in errs:
                if sel_layer is not None and e.layer_name != sel_layer:
                    continue
                if sel_rule is not None and e.rule_type != sel_rule:
                    continue
                if sel_sev is not None and e.severity != sel_sev:
                    continue
                if sel_geom is not None and e.geom_type != sel_geom:
                    continue
                if sel_status is not None and e.status != sel_status:
                    continue
                if sel_only and id(e) not in selected_err_ids:
                    continue
                filtered.append(e)

            self._filtered_errors = filtered
            self._populate_error_table(filtered, autofit=autofit)

            # When Selected Only is checked, keep all displayed rows visually highlighted
            if sel_only and self.error_table.rowCount() > 0:
                sel_model = self.error_table.selectionModel()
                sel_flags = (
                    QtCore.QItemSelectionModel.SelectionFlag.Select
                    | QtCore.QItemSelectionModel.SelectionFlag.Rows
                )
                for r in range(self.error_table.rowCount()):
                    sel_model.select(self.error_table.model().index(r, 0), sel_flags)

            total = len(errs)
            matched = len(filtered)
            shown = min(matched, self._max_display_rows)
            if sel_only:
                self.err_count_lbl.setText(f"Showing {shown:,} / {total:,} (selected)")
            elif matched > self._max_display_rows:
                self.err_count_lbl.setText(f"Showing {shown:,} of {matched:,} / {total:,} (use filters)")
            else:
                self.err_count_lbl.setText(f"Showing {matched:,} / {total:,}")
        finally:
            self._syncing_err_filters = False

    def _errors_for_export(self) -> List[TopologyError]:
        """Return either all errors or all currently filtered errors (never truncated by display cap)."""
        if not self.err_export_filtered_cb.isChecked():
            return list(self.topology_errors)
        return list(self._filtered_errors)

    def _export_topology_gpkg(self):
        errs = self._errors_for_export()
        if not errs:
            QtWidgets.QMessageBox.information(self, "Export", "No errors to export under current filter.")
            return
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Errors GeoPackage",
            f"TopoAudit_Errors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.gpkg",
            "GeoPackage (*.gpkg)",
        )
        if not fp:
            return
        ok, msg = export_errors_to_geopackage(errs, fp)
        if ok:
            QtWidgets.QMessageBox.information(self, "Exported", f"GeoPackage saved ({len(errs):,} error(s)):\n{fp}\n\n{msg}")
        else:
            QtWidgets.QMessageBox.critical(self, "Export Error", msg)

    def _export_topology_excel(self):
        errs = self._errors_for_export()
        if not errs:
            QtWidgets.QMessageBox.information(self, "Export", "No errors to export under current filter.")
            return
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Report Excel",
            f"TopoAudit_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
            "Excel (*.xlsx)",
        )
        if not fp:
            return
        try:
            export_topology_excel(errs, self.topology_stats, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved ({len(errs):,} error(s)):\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    def _export_topology_csv(self):
        errs = self._errors_for_export()
        if not errs:
            QtWidgets.QMessageBox.information(self, "Export", "No errors to export under current filter.")
            return
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Report CSV",
            f"TopoAudit_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            "CSV (*.csv)",
        )
        if not fp:
            return
        try:
            export_topology_csv(errs, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved ({len(errs):,} error(s)):\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    def _apply_styles(self, force: bool = False):
        if self._applying_styles:
            return
        dark = is_dark_theme(self)
        if not force and self._last_applied_dark == dark:
            return
        self._applying_styles = True
        try:
            self._last_applied_dark = dark
            pal = get_theme_palette(self, force_dark=dark)
            self.setStyleSheet(f"""
            QFrame#headerBanner {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {pal['header_grad_start']}, stop:1 {pal['header_grad_end']});
                border: 1px solid {pal['header_border']};
                border-radius: 6px;
            }}
            QLabel#appTitle {{ font-size: 11.5pt; font-weight: bold; color: #FFFFFF; }}
            QLabel#appSubtitle {{ font-size: 8pt; color: #94A3B8; }}
            QPushButton {{
                background-color: {pal['btn_bg']}; color: {pal['btn_fg']};
                border: 1px solid {pal['btn_border']}; border-radius: 4px;
                padding: 3px 7px; min-width: 0px; font-size: 8.5pt;
            }}
            QPushButton:hover {{ background-color: {pal['btn_hover_bg']}; border-color: {pal['btn_hover_border']}; }}
            QPushButton:disabled {{ background-color: {pal['btn_disabled_bg']}; color: {pal['btn_disabled_fg']}; border-color: {pal['btn_disabled_border']}; }}
            QPushButton#headerBtn {{
                background-color: #334155; color: #F8FAFC; font-size: 8pt;
                font-weight: bold; border: 1px solid #475569; border-radius: 4px;
                padding: 3px 7px;
            }}
            QPushButton#headerBtn:hover {{ background-color: #0284C7; border-color: #0284C7; }}
            QPushButton#primaryBtn {{
                background-color: #0284C7; color: white; font-weight: bold;
                border: none; border-radius: 4px; padding: 3px 8px;
            }}
            QPushButton#primaryBtn:hover {{ background-color: #0369A1; }}
            QPushButton#tealBtn {{
                background-color: #0D9488; color: white; font-weight: bold;
                border: none; border-radius: 4px; padding: 3px 7px;
            }}
            QPushButton#tealBtn:hover {{ background-color: #0F766E; }}
            QPushButton#successBtn {{
                background-color: #16A34A; color: white; font-weight: bold;
                border: none; border-radius: 4px; padding: 3px 7px;
            }}
            QPushButton#successBtn:hover {{ background-color: #15803D; }}
        """)

            # Apply theme-aware styles to KPI stat cards
            for card, accent_key in self._stat_cards:
                accent = pal.get(accent_key, accent_key)
                card.setStyleSheet(
                    f"QFrame#statCard {{ background: {pal['card_bg']}; border: 1px solid {pal['card_border']}; "
                    f"border-left: 3px solid {accent}; border-radius: 5px; }}"
                )
                card.title_label.setStyleSheet(f"font-size: 7pt; color: {pal['card_title']}; font-weight: bold;")
                card.value_label.setStyleSheet(f"font-size: 11.5pt; color: {accent}; font-weight: bold;")

            # Apply theme-aware styles to status & count labels
            self.audit_status_lbl.setStyleSheet(f"color: {pal['muted_text']}; font-size: 8.5pt;")
            self.err_count_lbl.setStyleSheet(f"color: {pal['subtle_text']}; font-size: 8pt;")
            self.topo_status_lbl.setStyleSheet(f"color: {pal['muted_text']}; font-size: 8.5pt;")

            # Refresh existing error table severity & status cell colors on live theme switch
            if hasattr(self, "error_table"):
                for r in range(self.error_table.rowCount()):
                    sev_item = self.error_table.item(r, 4)
                    if sev_item is not None:
                        txt = sev_item.text()
                        if txt == "CRITICAL":
                            sev_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_crit"])))
                        elif txt == "WARNING":
                            sev_item.setForeground(QtGui.QBrush(QtGui.QColor(pal["status_warn"])))
                    st_item = self.error_table.item(r, 7)
                    if st_item is not None:
                        self._style_status_item(st_item, st_item.text())
        finally:
            self._applying_styles = False
