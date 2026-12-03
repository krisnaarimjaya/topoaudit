"""
ui/dock_widget.py
Main dockable QGIS Plugin UI for TopoAudit (Tab 1: Spatial Data Audit, Tab 2: Topology Validation).
Supports Active QGIS Project layers + multi-format File/Folder sources (.gdb, .gpkg, .shp, .geojson),
live Map Canvas error preview, click-to-zoom/flash, error filtering, and Excel/CSV/GPKG exports.
"""

import os
from datetime import datetime
from typing import Dict, List, Optional

from qgis.PyQt import QtCore, QtGui, QtWidgets

from ..core.audit_engine import audit_sources
from ..core.data_source import (
    QGIS_PROJECT_SOURCE_ID,
    DataSourceItem,
    discover_sources,
)
from ..core.models import AuditRecord, TopologyError, TopologyRule
from ..exporters.report_exporter import (
    HAS_OPENPYXL,
    export_audit_csv,
    export_audit_excel,
    export_topology_csv,
    export_topology_excel,
)
from ..exporters.spatial_exporter import export_errors_to_geopackage
from ..topology import RuleRegistry, load_rules_from_json, save_rules_to_json
from ..topology.runner import run_topology_validation
from .dialogs import AddRuleDialog, FieldDetailDialog
from .map_preview import MapPreviewManager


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
        self.setMinimumWidth(460)

        # State
        self.audit_records: List[AuditRecord] = []
        self.audit_stats: Dict[str, int] = {}
        self.source_map: Dict[str, DataSourceItem] = {}

        self.topology_rules: List[TopologyRule] = []
        self.topology_errors: List[TopologyError] = []
        self.topology_stats: Dict[str, int] = {}

        self.audit_worker: Optional[AuditWorker] = None
        self.topo_worker: Optional[TopologyWorker] = None
        self._cancel_sync = False

        self._init_ui()
        self._apply_styles()

    def cleanup(self):
        """Stop any running background workers safely before plugin unload."""
        self._cancel_sync = True
        if self.audit_worker and self.audit_worker.isRunning():
            self.audit_worker.cancel()
            self.audit_worker.wait(2000)
        if self.topo_worker and self.topo_worker.isRunning():
            self.topo_worker.cancel()
            self.topo_worker.wait(2000)

    # ==========================================================================
    # UI Setup
    # ==========================================================================

    def _init_ui(self):
        root = QtWidgets.QWidget()
        self.setWidget(root)
        main_layout = QtWidgets.QVBoxLayout(root)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(8)

        # Compact Header
        header = QtWidgets.QFrame()
        header.setObjectName("headerBanner")
        h_lay = QtWidgets.QHBoxLayout(header)
        h_lay.setContentsMargins(12, 8, 12, 8)
        title_lbl = QtWidgets.QLabel("TopoAudit")
        title_lbl.setObjectName("appTitle")
        sub_lbl = QtWidgets.QLabel("Multi-Format Spatial Audit & Topology QC")
        sub_lbl.setObjectName("appSubtitle")
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(1)
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        h_lay.addLayout(title_col)
        h_lay.addStretch()
        badge = QtWidgets.QLabel("PyQGIS Native")
        badge.setObjectName("engineBadge")
        h_lay.addWidget(badge)
        main_layout.addWidget(header)

        # Tabs
        self.tabs = QtWidgets.QTabWidget()
        self.tab_audit = QtWidgets.QWidget()
        self.tab_topo = QtWidgets.QWidget()
        self._setup_tab_audit()
        self._setup_tab_topology()
        self.tabs.addTab(self.tab_audit, "1. Data Audit")
        self.tabs.addTab(self.tab_topo, "2. Topology QC")
        main_layout.addWidget(self.tabs)

    def _create_stat_card(self, title: str, value: str, color: str) -> QtWidgets.QFrame:
        card = QtWidgets.QFrame()
        card.setObjectName("statCard")
        card.setStyleSheet(
            f"QFrame#statCard {{ background: white; border: 1px solid #CBD5E1; "
            f"border-left: 4px solid {color}; border-radius: 6px; }}"
        )
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(1)
        t_lbl = QtWidgets.QLabel(title)
        t_lbl.setStyleSheet("font-size: 7.5pt; color: #64748B; font-weight: bold;")
        v_lbl = QtWidgets.QLabel(value)
        v_lbl.setStyleSheet(f"font-size: 13pt; color: {color}; font-weight: bold;")
        lay.addWidget(t_lbl)
        lay.addWidget(v_lbl)
        card.value_label = v_lbl
        return card

    # --------------------------------------------------------------------------
    # Tab 1: Multi-Format Spatial Data Audit
    # --------------------------------------------------------------------------

    def _setup_tab_audit(self):
        lay = QtWidgets.QVBoxLayout(self.tab_audit)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        # Input row
        mode_row = QtWidgets.QHBoxLayout()
        self.audit_mode_combo = QtWidgets.QComboBox()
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
        self.path_input = QtWidgets.QLineEdit()
        self.path_input.setPlaceholderText("Select spatial file, .gdb directory, or folder...")
        path_row.addWidget(self.path_input, 1)
        self.btn_browse_file = QtWidgets.QPushButton("File...")
        self.btn_browse_file.clicked.connect(self._browse_file)
        path_row.addWidget(self.btn_browse_file)
        self.btn_browse_dir = QtWidgets.QPushButton("Folder / GDB...")
        self.btn_browse_dir.clicked.connect(self._browse_folder)
        path_row.addWidget(self.btn_browse_dir)
        self.path_row_widget.setVisible(False)
        lay.addWidget(self.path_row_widget)

        # Stat cards
        cards = QtWidgets.QHBoxLayout()
        self.card_sources = self._create_stat_card("SOURCES", "0", "#0284C7")
        self.card_layers = self._create_stat_card("LAYERS", "0", "#2563EB")
        self.card_features = self._create_stat_card("FEATURES", "0", "#10B981")
        self.card_empty = self._create_stat_card("EMPTY", "0", "#F59E0B")
        self.card_nosrid = self._create_stat_card("NO SRID", "0", "#EF4444")
        for c in (self.card_sources, self.card_layers, self.card_features, self.card_empty, self.card_nosrid):
            cards.addWidget(c)
        lay.addLayout(cards)

        # Search & Export bar
        f_row = QtWidgets.QHBoxLayout()
        self.audit_search = QtWidgets.QLineEdit()
        self.audit_search.setPlaceholderText("Filter layer, source, dataset, CRS...")
        self.audit_search.textChanged.connect(self._filter_audit_table)
        f_row.addWidget(self.audit_search, 1)

        self.audit_status_filter = QtWidgets.QComboBox()
        self.audit_status_filter.addItems(["All", "OK", "EMPTY (0)", "NO SRID"])
        self.audit_status_filter.currentIndexChanged.connect(self._filter_audit_table)
        f_row.addWidget(self.audit_status_filter)

        self.btn_audit_xlsx = QtWidgets.QPushButton("Excel")
        self.btn_audit_xlsx.setObjectName("successBtn")
        self.btn_audit_xlsx.setEnabled(False)
        self.btn_audit_xlsx.clicked.connect(self._export_audit_excel)
        f_row.addWidget(self.btn_audit_xlsx)

        self.btn_audit_csv = QtWidgets.QPushButton("CSV")
        self.btn_audit_csv.setEnabled(False)
        self.btn_audit_csv.clicked.connect(self._export_audit_csv)
        f_row.addWidget(self.btn_audit_csv)
        lay.addLayout(f_row)

        # Audit Table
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
        self.audit_table.setSortingEnabled(True)
        self.audit_table.cellDoubleClicked.connect(self._on_audit_row_double_clicked)
        lay.addWidget(self.audit_table, 1)

        # Status & progress
        s_row = QtWidgets.QHBoxLayout()
        self.audit_status_lbl = QtWidgets.QLabel("Ready. Double-click a row to inspect attribute fields.")
        self.audit_status_lbl.setStyleSheet("color: #475569; font-size: 8.5pt;")
        s_row.addWidget(self.audit_status_lbl, 1)
        self.audit_progress = QtWidgets.QProgressBar()
        self.audit_progress.setVisible(False)
        self.audit_progress.setFixedWidth(160)
        s_row.addWidget(self.audit_progress)
        lay.addLayout(s_row)

    # --------------------------------------------------------------------------
    # Tab 2: Topology Validation & Live Map Preview
    # --------------------------------------------------------------------------

    def _setup_tab_topology(self):
        lay = QtWidgets.QVBoxLayout(self.tab_topo)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(8)

        # Target & Tolerance row
        t_row = QtWidgets.QHBoxLayout()
        t_row.addWidget(QtWidgets.QLabel("Target:"))
        self.topo_source_combo = QtWidgets.QComboBox()
        self.topo_source_combo.addItem("(Run Tab 1 Audit first)")
        t_row.addWidget(self.topo_source_combo, 1)

        self.topo_batch_cb = QtWidgets.QCheckBox("All Sources")
        t_row.addWidget(self.topo_batch_cb)

        t_row.addWidget(QtWidgets.QLabel("Tol:"))
        self.topo_tol_spin = QtWidgets.QDoubleSpinBox()
        self.topo_tol_spin.setRange(0.0001, 100.0)
        self.topo_tol_spin.setDecimals(4)
        self.topo_tol_spin.setValue(0.0010)
        self.topo_tol_spin.setSuffix(" m")
        self.topo_tol_spin.setFixedWidth(92)
        t_row.addWidget(self.topo_tol_spin)
        lay.addLayout(t_row)

        # Rule toolbar
        r_bar = QtWidgets.QHBoxLayout()
        self.btn_gen_rules = QtWidgets.QPushButton("Auto-Generate Rules")
        self.btn_gen_rules.setObjectName("tealBtn")
        self.btn_gen_rules.setEnabled(False)
        self.btn_gen_rules.clicked.connect(self._generate_rules_from_audit)
        r_bar.addWidget(self.btn_gen_rules)

        self.btn_add_rule = QtWidgets.QPushButton("+ Add Rule")
        self.btn_add_rule.clicked.connect(self._open_add_rule_dialog)
        r_bar.addWidget(self.btn_add_rule)

        self.btn_del_rule = QtWidgets.QPushButton("- Remove")
        self.btn_del_rule.clicked.connect(self._delete_selected_rule)
        r_bar.addWidget(self.btn_del_rule)

        self.btn_clear_rules = QtWidgets.QPushButton("Clear")
        self.btn_clear_rules.clicked.connect(self._clear_all_rules)
        r_bar.addWidget(self.btn_clear_rules)

        r_bar.addStretch()

        self.btn_load_json = QtWidgets.QPushButton("Load JSON")
        self.btn_load_json.clicked.connect(self._load_rules_json)
        r_bar.addWidget(self.btn_load_json)

        self.btn_save_json = QtWidgets.QPushButton("Save JSON")
        self.btn_save_json.clicked.connect(self._save_rules_json)
        r_bar.addWidget(self.btn_save_json)
        lay.addLayout(r_bar)

        # Rule Matrix Table
        self.rule_table = QtWidgets.QTableWidget()
        self.rule_table.setColumnCount(7)
        self.rule_table.setHorizontalHeaderLabels(["On", "ID", "Layer (A)", "Rule", "Ref (B)", "Tol (m)", "Severity"])
        self.rule_table.verticalHeader().setVisible(False)
        self.rule_table.setAlternatingRowColors(True)
        self.rule_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.rule_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.rule_table.setColumnWidth(0, 36)
        self.rule_table.setColumnWidth(1, 56)
        self.rule_table.setColumnWidth(5, 68)
        self.rule_table.setColumnWidth(6, 74)
        self.rule_table.setMaximumHeight(165)
        lay.addWidget(self.rule_table)

        # Execution & Map Preview bar
        e_bar = QtWidgets.QHBoxLayout()
        self.btn_run_topo = QtWidgets.QPushButton("Run Topology QC")
        self.btn_run_topo.setObjectName("primaryBtn")
        self.btn_run_topo.clicked.connect(self.start_topology_validation)
        e_bar.addWidget(self.btn_run_topo)

        self.btn_cancel_topo = QtWidgets.QPushButton("Stop")
        self.btn_cancel_topo.setEnabled(False)
        self.btn_cancel_topo.clicked.connect(self.cancel_topology_validation)
        e_bar.addWidget(self.btn_cancel_topo)

        self.btn_preview_map = QtWidgets.QPushButton("Preview on Map")
        self.btn_preview_map.setEnabled(False)
        self.btn_preview_map.clicked.connect(self._render_preview_on_map)
        e_bar.addWidget(self.btn_preview_map)

        self.btn_clear_map = QtWidgets.QPushButton("Clear Map")
        self.btn_clear_map.clicked.connect(self.preview_mgr.clear_preview_layers)
        e_bar.addWidget(self.btn_clear_map)

        e_bar.addStretch()

        self.topo_progress = QtWidgets.QProgressBar()
        self.topo_progress.setVisible(False)
        self.topo_progress.setFixedWidth(140)
        e_bar.addWidget(self.topo_progress)
        lay.addLayout(e_bar)

        # Error Stat cards
        ecards = QtWidgets.QHBoxLayout()
        self.card_err_total = self._create_stat_card("TOTAL ERRORS", "0", "#DC2626")
        self.card_err_crit = self._create_stat_card("CRITICAL", "0", "#EF4444")
        self.card_err_warn = self._create_stat_card("WARNING", "0", "#F59E0B")
        for c in (self.card_err_total, self.card_err_crit, self.card_err_warn):
            ecards.addWidget(c)
        lay.addLayout(ecards)

        # Error Filter & Export bar
        ef_bar = QtWidgets.QHBoxLayout()
        self.err_search = QtWidgets.QLineEdit()
        self.err_search.setPlaceholderText("Filter layer, rule, FID, description...")
        self.err_search.textChanged.connect(self._filter_error_table)
        ef_bar.addWidget(self.err_search, 1)

        self.err_sev_filter = QtWidgets.QComboBox()
        self.err_sev_filter.addItems(["All Severity", "CRITICAL", "WARNING", "INFO"])
        self.err_sev_filter.currentIndexChanged.connect(self._filter_error_table)
        ef_bar.addWidget(self.err_sev_filter)

        self.btn_topo_gpkg = QtWidgets.QPushButton("Export GPKG")
        self.btn_topo_gpkg.setEnabled(False)
        self.btn_topo_gpkg.clicked.connect(self._export_topology_gpkg)
        ef_bar.addWidget(self.btn_topo_gpkg)

        self.btn_topo_xlsx = QtWidgets.QPushButton("Excel")
        self.btn_topo_xlsx.setObjectName("successBtn")
        self.btn_topo_xlsx.setEnabled(False)
        self.btn_topo_xlsx.clicked.connect(self._export_topology_excel)
        ef_bar.addWidget(self.btn_topo_xlsx)

        self.btn_topo_csv = QtWidgets.QPushButton("CSV")
        self.btn_topo_csv.setEnabled(False)
        self.btn_topo_csv.clicked.connect(self._export_topology_csv)
        ef_bar.addWidget(self.btn_topo_csv)
        lay.addLayout(ef_bar)

        # Error Table (click row -> Zoom & Flash on QGIS Map Canvas!)
        self.error_table = QtWidgets.QTableWidget()
        self.error_table.setColumnCount(7)
        self.error_table.setHorizontalHeaderLabels([
            "No", "Layer", "FID", "Rule", "Severity", "Geom", "Description"
        ])
        self.error_table.verticalHeader().setVisible(False)
        self.error_table.setAlternatingRowColors(True)
        self.error_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.error_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.error_table.setSortingEnabled(True)
        self.error_table.horizontalHeader().setSectionResizeMode(6, QtWidgets.QHeaderView.Stretch)
        self.error_table.setColumnWidth(0, 44)
        self.error_table.setColumnWidth(2, 72)
        self.error_table.setColumnWidth(4, 70)
        self.error_table.setColumnWidth(5, 68)
        self.error_table.cellClicked.connect(self._on_error_row_clicked)
        lay.addWidget(self.error_table, 1)

        self.topo_status_lbl = QtWidgets.QLabel("Click any error row to zoom & flash on the QGIS Map Canvas.")
        self.topo_status_lbl.setStyleSheet("color: #475569; font-size: 8.5pt;")
        lay.addWidget(self.topo_status_lbl)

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

        srid_item = QtWidgets.QTableWidgetItem(rec.srid)
        if rec.srid == "Undefined":
            srid_item.setForeground(QtGui.QBrush(QtGui.QColor("#DC2626")))
        self.audit_table.setItem(row, 7, srid_item)
        self.audit_table.setItem(row, 8, QtWidgets.QTableWidgetItem(rec.crs_name))

        cnt_item = NumericItem(rec.record_count)
        cnt_item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        if rec.record_count == 0:
            cnt_item.setForeground(QtGui.QBrush(QtGui.QColor("#D97706")))
        self.audit_table.setItem(row, 9, cnt_item)

        self.audit_table.setItem(row, 10, QtWidgets.QTableWidgetItem(rec.primary_key))
        self.audit_table.setItem(row, 11, QtWidgets.QTableWidgetItem(rec.global_id))

        qc_item = QtWidgets.QTableWidgetItem(rec.qc_status)
        qc_item.setTextAlignment(QtCore.Qt.AlignCenter)
        qc_item.setForeground(
            QtGui.QBrush(QtGui.QColor("#16A34A" if rec.qc_status == "OK" else "#DC2626"))
        )
        self.audit_table.setItem(row, 12, qc_item)

    def _on_audit_finished(self, records: List[AuditRecord], stats: Dict[str, int]):
        self.audit_stats = stats
        self.audit_table.setSortingEnabled(True)
        self.audit_table.resizeColumnsToContents()

        self.btn_run_audit.setEnabled(True)
        self.btn_cancel_audit.setEnabled(False)
        self.audit_progress.setVisible(False)
        self.btn_audit_xlsx.setEnabled(len(records) > 0 and HAS_OPENPYXL)
        self.btn_audit_csv.setEnabled(len(records) > 0)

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
            )
            self.audit_table.setRowHidden(row, not (match_q and match_st))

    def _on_audit_row_double_clicked(self, row: int, _col: int):
        item = self.audit_table.item(row, 0)
        if not item:
            return
        rec: Optional[AuditRecord] = item.data(QtCore.Qt.UserRole)
        if rec:
            FieldDetailDialog(rec.layer_name, rec.fields_info, self).exec_()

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
        new_rules = RuleRegistry.generate_default_rules(layers_info, default_tolerance=self.topo_tol_spin.value())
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

    def _open_add_rule_dialog(self):
        rows = self._selected_audit_records()
        if not rows:
            QtWidgets.QMessageBox.warning(self, "Warning", "Run Tab 1 Audit first to populate available layers.")
            return
        meta = {
            r.layer_name: {"geom_type": r.geom_type, "category": r.geom_category}
            for r in rows
        }
        dlg = AddRuleDialog(meta, self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            rule = dlg.get_rule(f"R_{len(self.topology_rules) + 1:03d}")
            self.topology_rules.append(rule)
            self._refresh_rule_table()

    def _delete_selected_rule(self):
        rows = sorted({idx.row() for idx in self.rule_table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.topology_rules):
                self.topology_rules.pop(r)
        self._refresh_rule_table()

    def _clear_all_rules(self):
        self.topology_rules.clear()
        self._refresh_rule_table()

    def _refresh_rule_table(self):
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
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor("#DC2626")))
            elif rule.severity == "WARNING":
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor("#D97706")))
            self.rule_table.setItem(idx, 6, sev_item)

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

    def start_topology_validation(self):
        enabled = [r for r in self.topology_rules if r.enabled]
        if not enabled:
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

        self.topology_errors.clear()
        self.error_table.setSortingEnabled(False)
        self.error_table.setRowCount(0)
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
            errors, stats = run_topology_validation(
                targets,
                enabled,
                on_progress=self._on_topo_progress_sync,
                on_log=lambda m: self.topo_status_lbl.setText(m),
                cancel_check=lambda: self._cancel_sync,
            )
            self._on_topo_finished(errors, stats)
        else:
            self.topo_worker = TopologyWorker(targets, enabled)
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

    def _on_topo_progress_sync(self, current: int, total: int, msg: str):
        self._on_topo_progress(current, total, msg)
        QtWidgets.QApplication.processEvents()

    def _on_topo_progress(self, current: int, total: int, msg: str):
        self.topo_progress.setValue(int((current / max(1, total)) * 100))
        self.topo_status_lbl.setText(msg)

    def _on_topo_finished(self, errors: List[TopologyError], stats: Dict[str, int]):
        self.topology_errors = errors
        self.topology_stats = stats

        # Batch-populate error table cleanly with sorting disabled for fast rendering
        self.error_table.setSortingEnabled(False)
        self.error_table.setRowCount(len(errors))
        for idx, err in enumerate(errors):
            no_item = NumericItem(idx + 1)
            no_item.setTextAlignment(QtCore.Qt.AlignCenter)
            no_item.setData(QtCore.Qt.UserRole, err)
            self.error_table.setItem(idx, 0, no_item)
            self.error_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(err.layer_name))

            fid_txt = str(err.feature_id)
            if err.ref_feature_id is not None:
                fid_txt += f" & {err.ref_feature_id}"
            self.error_table.setItem(idx, 2, QtWidgets.QTableWidgetItem(fid_txt))
            self.error_table.setItem(idx, 3, QtWidgets.QTableWidgetItem(err.rule_type))

            sev_item = QtWidgets.QTableWidgetItem(err.severity)
            sev_item.setTextAlignment(QtCore.Qt.AlignCenter)
            if err.severity == "CRITICAL":
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor("#DC2626")))
            elif err.severity == "WARNING":
                sev_item.setForeground(QtGui.QBrush(QtGui.QColor("#D97706")))
            self.error_table.setItem(idx, 4, sev_item)

            self.error_table.setItem(idx, 5, QtWidgets.QTableWidgetItem(err.geom_type))
            self.error_table.setItem(idx, 6, QtWidgets.QTableWidgetItem(err.description))

        self.error_table.setSortingEnabled(True)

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

    def _render_preview_on_map(self):
        if self.topology_errors:
            n = self.preview_mgr.render_errors(self.topology_errors)
            self.topo_status_lbl.setText(f"Rendered {n} error layer(s) under 'TopoAudit Errors' group.")

    def _on_error_row_clicked(self, row: int, _col: int):
        item = self.error_table.item(row, 0)
        if not item:
            return
        err: Optional[TopologyError] = item.data(QtCore.Qt.UserRole)
        if err:
            self.preview_mgr.zoom_and_flash(err)

    def _filter_error_table(self):
        q = self.err_search.text().strip().lower()
        sev_idx = self.err_sev_filter.currentIndex()
        sev_target = self.err_sev_filter.currentText()
        for row in range(self.error_table.rowCount()):
            txt = " ".join(
                (self.error_table.item(row, c).text().lower() if self.error_table.item(row, c) else "")
                for c in (1, 2, 3, 6)
            )
            match_q = (not q) or (q in txt)
            sev = self.error_table.item(row, 4).text() if self.error_table.item(row, 4) else ""
            match_s = (sev_idx == 0) or (sev == sev_target)
            self.error_table.setRowHidden(row, not (match_q and match_s))

    def _export_topology_gpkg(self):
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Errors GeoPackage",
            f"TopoAudit_Errors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.gpkg",
            "GeoPackage (*.gpkg)",
        )
        if not fp:
            return
        ok, msg = export_errors_to_geopackage(self.topology_errors, fp)
        if ok:
            QtWidgets.QMessageBox.information(self, "Exported", f"GeoPackage saved:\n{fp}\n\n{msg}")
        else:
            QtWidgets.QMessageBox.critical(self, "Export Error", msg)

    def _export_topology_excel(self):
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Report Excel",
            f"TopoAudit_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
            "Excel (*.xlsx)",
        )
        if not fp:
            return
        try:
            export_topology_excel(self.topology_errors, self.topology_stats, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved:\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    def _export_topology_csv(self):
        fp, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Topology Report CSV",
            f"TopoAudit_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            "CSV (*.csv)",
        )
        if not fp:
            return
        try:
            export_topology_csv(self.topology_errors, fp)
            QtWidgets.QMessageBox.information(self, "Exported", f"Saved:\n{fp}")
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export Error", str(exc))

    def _apply_styles(self):
        self.setStyleSheet("""
            QFrame#headerBanner {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0F172A, stop:1 #1E293B);
                border-radius: 6px;
            }
            QLabel#appTitle { font-size: 12pt; font-weight: bold; color: #FFFFFF; }
            QLabel#appSubtitle { font-size: 8.5pt; color: #94A3B8; }
            QLabel#engineBadge {
                background-color: #0284C7; color: white; font-size: 8pt;
                font-weight: bold; padding: 3px 8px; border-radius: 5px;
            }
            QPushButton#primaryBtn {
                background-color: #0284C7; color: white; font-weight: bold;
                border: none; border-radius: 5px; padding: 5px 12px;
            }
            QPushButton#primaryBtn:hover { background-color: #0369A1; }
            QPushButton#tealBtn {
                background-color: #0D9488; color: white; font-weight: bold;
                border: none; border-radius: 5px; padding: 5px 10px;
            }
            QPushButton#tealBtn:hover { background-color: #0F766E; }
            QPushButton#successBtn {
                background-color: #16A34A; color: white; font-weight: bold;
                border: none; border-radius: 5px; padding: 5px 10px;
            }
            QPushButton#successBtn:hover { background-color: #15803D; }
        """)
