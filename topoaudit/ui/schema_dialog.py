"""
ui/schema_dialog.py
Embedded Schema & Attribute Domain Validator tab widget for TopoAudit (Tab 3: Schema & Domain).

Allows users to:
1. Validate audited layers against a JSON schema template or a reference GPKG/GDB/SHP dataset.
2. Export a starter JSON schema template directly from the current Tab 1 Audit results.
3. Define quick ad-hoc attribute rules (Not NULL/Empty, Allowed Domain Values, Numeric Interval/Multiple,
   and Numeric Min/Max Range) without writing JSON manually, and optionally save them as JSON.
4. Inspect aggregated issues with sample FIDs (non-blocking alongside QGIS Map Canvas & Attribute Table)
   and export reports to Excel (.xlsx) or CSV.
"""

import os
from typing import Any, Dict, List, Optional

from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.core import QgsProject, QgsVectorLayer

from ..core.models import AuditRecord
from ..core.schema_validator import (
    SchemaValidationIssue,
    build_schema_template_from_records,
    export_schema_issues_csv,
    export_schema_issues_excel,
    load_schema_template,
    save_schema_template,
    validate_schema_and_domains,
)
from .theme import get_theme_palette


class SchemaValidatorWidget(QtWidgets.QWidget):
    """Embeddable Tab 3 widget for running Schema Structure & Attribute Domain QC on audited layers."""

    def __init__(self, audit_records: Optional[List[AuditRecord]] = None, iface=None, parent=None):
        super().__init__(parent)
        self._iface = iface
        self._audit_records: List[AuditRecord] = list(audit_records or [])
        self._loaded_template: Optional[Dict[str, Any]] = None
        # Optional explicit subset & pairing: {template_layer_name: target_audited_layer_name_or_empty}
        self._selected_template_layers: Optional[Dict[str, str]] = None
        self._quick_rules: List[Dict[str, Any]] = []
        self._issues: List[SchemaValidationIssue] = []
        self._displayed_issues: List[SchemaValidationIssue] = []
        self._cancel_requested: bool = False
        self._records_by_layer: Dict[str, AuditRecord] = {}

        self._init_ui()
        self.set_audit_records(self._audit_records)

    def minimumSizeHint(self):
        return QtCore.QSize(220, 260)

    def sizeHint(self):
        return QtCore.QSize(420, 480)

    @staticmethod
    def _configure_table(table: QtWidgets.QTableWidget):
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

    def set_audit_records(self, audit_records: List[AuditRecord]):
        """Refresh available layers, fields, and duplicate-name notice after Tab 1 Audit."""
        self._audit_records = list(audit_records or [])
        self._records_by_layer.clear()
        name_counts: Dict[str, int] = {}
        for rec in self._audit_records:
            self._records_by_layer.setdefault(rec.layer_name, rec)
            name_counts[rec.layer_name] = name_counts.get(rec.layer_name, 0) + 1

        dups = [n for n, c in name_counts.items() if c > 1]
        if dups:
            self.dup_warn_lbl.setText(
                f"Note: Duplicate layer name(s) detected ({', '.join(dups)}). "
                "Rename layers in the QGIS Layers Panel (e.g. Layer_Source vs Layer_Gen) "
                "to distinguish them in Schema QC and Topology QC."
            )
            self.dup_warn_lbl.setVisible(True)
        else:
            self.dup_warn_lbl.setVisible(False)

        prev_layer = self.q_layer_combo.currentText()
        self.q_layer_combo.blockSignals(True)
        self.q_layer_combo.clear()
        for lname in sorted(self._records_by_layer.keys()):
            self.q_layer_combo.addItem(lname)
        if prev_layer and prev_layer in self._records_by_layer:
            self.q_layer_combo.setCurrentText(prev_layer)
        self.q_layer_combo.blockSignals(False)
        self._on_quick_layer_changed(self.q_layer_combo.currentText())

        n = len(self._audit_records)
        if n > 0:
            self.status_lbl.setText(f"Ready ({n} audited layer(s) available).")
        else:
            self.status_lbl.setText("Run Tab 1 Data Audit first to load layers.")

    def apply_theme(self):
        """Re-apply theme colors to status/severity cells when QGIS Light/Dark theme changes."""
        self._populate_results_table()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _init_ui(self):
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        splitter.setChildrenCollapsible(False)

        # Top pane: Mode Tabs (Template Comparison vs Quick Attribute & Domain Rules)
        self.mode_tabs = QtWidgets.QTabWidget()
        self.tab_template = QtWidgets.QWidget()
        self.tab_quick = QtWidgets.QWidget()
        self._setup_tab_template()
        self._setup_tab_quick()
        self.mode_tabs.addTab(self.tab_template, "Template Comparison (JSON / GPKG / GDB)")
        self.mode_tabs.addTab(self.tab_quick, "Quick Attribute && Domain Rules")
        splitter.addWidget(self.mode_tabs)

        # Bottom pane: Action bar + Filter bar + Results table
        bottom = QtWidgets.QWidget()
        b_lay = QtWidgets.QVBoxLayout(bottom)
        b_lay.setContentsMargins(0, 2, 0, 0)
        b_lay.setSpacing(4)

        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(4)

        self.btn_run = QtWidgets.QPushButton("Run Schema && Domain QC")
        self.btn_run.setObjectName("primaryBtn")
        self.btn_run.setToolTip(
            "Run loaded Template Comparison and/or Quick Attribute & Domain Rules together in one pass"
        )
        self.btn_run.clicked.connect(self._run_validation)
        act_row.addWidget(self.btn_run)

        self.btn_stop = QtWidgets.QPushButton("Stop")
        self.btn_stop.setToolTip("Cancel the currently running validation scan")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._request_cancel)
        act_row.addWidget(self.btn_stop)

        self.btn_clear_results = QtWidgets.QPushButton("Clear")
        self.btn_clear_results.setToolTip("Clear validation results table")
        self.btn_clear_results.clicked.connect(self._clear_results)
        act_row.addWidget(self.btn_clear_results)

        act_row.addStretch()

        self.btn_export_xlsx = QtWidgets.QPushButton("Excel")
        self.btn_export_xlsx.setObjectName("successBtn")
        self.btn_export_xlsx.setToolTip(
            "Export validation issues to a 2-sheet Excel (.xlsx) report (Schema_Structure & Attribute_Domain)"
        )
        self.btn_export_xlsx.setEnabled(False)
        self.btn_export_xlsx.clicked.connect(self._export_excel)
        act_row.addWidget(self.btn_export_xlsx)

        self.btn_export_csv = QtWidgets.QPushButton("CSV")
        self.btn_export_csv.setToolTip("Export validation issues to a UTF-8 CSV (.csv) file")
        self.btn_export_csv.setEnabled(False)
        self.btn_export_csv.clicked.connect(self._export_csv)
        act_row.addWidget(self.btn_export_csv)
        b_lay.addLayout(act_row)

        # Filter & Summary bar
        filt_row = QtWidgets.QHBoxLayout()
        filt_row.setSpacing(4)
        self.summary_lbl = QtWidgets.QLabel("Issues: 0  |  Schema: 0  |  Domain: 0")
        self.summary_lbl.setStyleSheet("font-weight: bold; font-size: 8.5pt;")
        filt_row.addWidget(self.summary_lbl)
        filt_row.addStretch()

        self.filter_scope_combo = QtWidgets.QComboBox()
        self.filter_scope_combo.setToolTip("Filter by check scope: Schema Structure vs Attribute & Domain")
        self.filter_scope_combo.addItems(["All Scope", "SCHEMA", "DOMAIN"])
        self.filter_scope_combo.currentIndexChanged.connect(self._populate_results_table)
        filt_row.addWidget(self.filter_scope_combo)

        self.filter_sev_combo = QtWidgets.QComboBox()
        self.filter_sev_combo.setToolTip("Filter displayed issues by severity level")
        self.filter_sev_combo.addItems(["All Severity", "CRITICAL", "WARNING", "INFO"])
        self.filter_sev_combo.currentIndexChanged.connect(self._populate_results_table)
        filt_row.addWidget(self.filter_sev_combo)

        self.filter_search = QtWidgets.QLineEdit()
        self.filter_search.setPlaceholderText("Filter layer, field, check...")
        self.filter_search.setToolTip(
            "Type keywords to filter issues by layer name, field name, check type, or description"
        )
        self.filter_search.setMinimumWidth(70)
        self.filter_search.setMaximumWidth(180)
        self.filter_search.textChanged.connect(self._populate_results_table)
        filt_row.addWidget(self.filter_search)
        b_lay.addLayout(filt_row)

        # Results Table (double-click or right-click DOMAIN row to select & zoom violating features in QGIS)
        self.results_table = QtWidgets.QTableWidget()
        self.results_table.setColumnCount(9)
        self.results_table.setHorizontalHeaderLabels([
            "No", "Scope", "Layer", "Field", "Check Type", "Severity", "Affected", "Sample FIDs", "Description"
        ])
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.results_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.results_table.setSortingEnabled(True)
        self.results_table.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.results_table.customContextMenuRequested.connect(self._on_results_context_menu)
        self.results_table.cellDoubleClicked.connect(self._on_result_row_double_clicked)
        self._configure_table(self.results_table)
        self.results_table.setColumnWidth(0, 38)
        self.results_table.setColumnWidth(1, 68)
        self.results_table.setColumnWidth(2, 130)
        self.results_table.setColumnWidth(3, 100)
        self.results_table.setColumnWidth(4, 130)
        self.results_table.setColumnWidth(5, 74)
        self.results_table.setColumnWidth(6, 66)
        self.results_table.setColumnWidth(7, 130)
        self.results_table.setColumnWidth(8, 280)
        self.results_table.setMinimumHeight(48)
        b_lay.addWidget(self.results_table, 1)

        splitter.addWidget(bottom)
        splitter.setSizes([210, 320])
        root.addWidget(splitter, 1)

        # Status & progress row
        s_row = QtWidgets.QHBoxLayout()
        s_row.setSpacing(4)
        self.status_lbl = QtWidgets.QLabel("Run Tab 1 Data Audit first to load layers.")
        self.status_lbl.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.status_lbl.setStyleSheet("color: #475569; font-size: 8.5pt;")
        s_row.addWidget(self.status_lbl, 1)
        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setFixedWidth(110)
        s_row.addWidget(self.progress_bar)
        root.addLayout(s_row)

    def _setup_tab_template(self):
        lay = QtWidgets.QVBoxLayout(self.tab_template)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(6)

        desc = QtWidgets.QLabel(
            "Compare audited layers against a JSON schema template (structure + domain/null/interval rules) "
            "or a reference spatial dataset (.gpkg, .gdb, .shp, .geojson)."
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)

        path_row = QtWidgets.QHBoxLayout()
        path_row.setSpacing(4)
        self.template_path_edit = QtWidgets.QLineEdit()
        self.template_path_edit.setPlaceholderText("Select .json template or reference .gpkg / .gdb / .shp...")
        self.template_path_edit.setToolTip(
            "Path to a TopoAudit JSON schema template or a reference spatial dataset (.gpkg, .gdb, .shp, .geojson)"
        )
        path_row.addWidget(self.template_path_edit, 1)

        btn_browse_file = QtWidgets.QPushButton("File...")
        btn_browse_file.setToolTip("Select a .json schema template or a reference .gpkg / .shp / .geojson file")
        btn_browse_file.clicked.connect(self._browse_template_file)
        path_row.addWidget(btn_browse_file)

        btn_browse_gdb = QtWidgets.QPushButton(".gdb...")
        btn_browse_gdb.setToolTip("Select a reference File Geodatabase (.gdb) folder to compare schema against")
        btn_browse_gdb.clicked.connect(self._browse_template_gdb)
        path_row.addWidget(btn_browse_gdb)

        btn_clear_tpl = QtWidgets.QPushButton("×")
        btn_clear_tpl.setFixedWidth(26)
        btn_clear_tpl.setToolTip("Unload current schema template")
        btn_clear_tpl.clicked.connect(self._clear_loaded_template)
        path_row.addWidget(btn_clear_tpl)
        lay.addLayout(path_row)

        opt_row = QtWidgets.QHBoxLayout()
        opt_row.setSpacing(6)
        self.only_audited_cb = QtWidgets.QCheckBox("Only audited layers")
        self.only_audited_cb.setToolTip(
            "When checked, skips MISSING_LAYER checks for template layers not loaded in Tab 1 Audit "
            "(ideal when validating 1-2 layers against a full multi-layer .gdb / .gpkg schema)"
        )
        opt_row.addWidget(self.only_audited_cb)

        self.strict_extra_cb = QtWidgets.QCheckBox("Flag extra layers")
        self.strict_extra_cb.setToolTip(
            "When checked, reports an INFO issue for any audited layer that is not defined in the template"
        )
        opt_row.addWidget(self.strict_extra_cb)
        opt_row.addStretch()

        self.btn_pair_layers = QtWidgets.QPushButton("Select / Pair Layers...")
        self.btn_pair_layers.setToolTip(
            "Choose specific layer(s) inside the loaded .json / .gpkg / .gdb template and "
            "optionally pair renamed audited layers (e.g. Layer_25K -> Layer)"
        )
        self.btn_pair_layers.setEnabled(False)
        self.btn_pair_layers.clicked.connect(self._open_layer_pairing_dialog)
        opt_row.addWidget(self.btn_pair_layers)

        btn_gen_tpl = QtWidgets.QPushButton("Export Template...")
        btn_gen_tpl.setToolTip(
            "Generate a starter .json schema template from the currently audited Tab 1 layers"
        )
        btn_gen_tpl.clicked.connect(self._export_starter_template)
        opt_row.addWidget(btn_gen_tpl)
        lay.addLayout(opt_row)

        self.template_info_lbl = QtWidgets.QLabel("No template loaded.")
        self.template_info_lbl.setWordWrap(True)
        lay.addWidget(self.template_info_lbl)
        lay.addStretch()

    def _setup_tab_quick(self):
        lay = QtWidgets.QVBoxLayout(self.tab_quick)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        self.dup_warn_lbl = QtWidgets.QLabel("")
        self.dup_warn_lbl.setWordWrap(True)
        self.dup_warn_lbl.setStyleSheet("color: #D97706; font-size: 8.5pt; font-weight: bold;")
        self.dup_warn_lbl.setVisible(False)
        lay.addWidget(self.dup_warn_lbl)

        # Row 1: Layer, Field, Not Null
        r1 = QtWidgets.QHBoxLayout()
        r1.setSpacing(4)
        r1.addWidget(QtWidgets.QLabel("Layer:"))
        self.q_layer_combo = QtWidgets.QComboBox()
        self.q_layer_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.q_layer_combo.setMinimumContentsLength(6)
        self.q_layer_combo.setToolTip("Select the audited layer to validate")
        self.q_layer_combo.currentTextChanged.connect(self._on_quick_layer_changed)
        r1.addWidget(self.q_layer_combo, 1)

        r1.addWidget(QtWidgets.QLabel("Field:"))
        self.q_field_combo = QtWidgets.QComboBox()
        self.q_field_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.q_field_combo.setMinimumContentsLength(6)
        self.q_field_combo.setToolTip("Select the attribute field to check on the chosen layer")
        r1.addWidget(self.q_field_combo, 1)

        self.q_not_null_cb = QtWidgets.QCheckBox("Not NULL")
        self.q_not_null_cb.setToolTip("Flag features where this field is NULL, empty, or whitespace-only")
        self.q_not_null_cb.setChecked(True)
        r1.addWidget(self.q_not_null_cb)
        lay.addLayout(r1)

        # Row 2: Domain, Multiple Of, Min/Max
        r2 = QtWidgets.QHBoxLayout()
        r2.setSpacing(4)
        r2.addWidget(QtWidgets.QLabel("Domain:"))
        self.q_domain_edit = QtWidgets.QLineEdit()
        self.q_domain_edit.setPlaceholderText("e.g. A, B, C")
        self.q_domain_edit.setToolTip(
            "Optional comma-separated list of allowed domain values (case-insensitive). "
            "Leave blank to skip domain checking."
        )
        r2.addWidget(self.q_domain_edit, 2)

        r2.addWidget(QtWidgets.QLabel("Step:"))
        self.q_mult_edit = QtWidgets.QLineEdit()
        self.q_mult_edit.setPlaceholderText("e.g. 20")
        self.q_mult_edit.setToolTip(
            "Optional numeric step/interval (e.g. 20 for 20 m contour intervals). "
            "Flags numeric values not evenly divisible by this step."
        )
        self.q_mult_edit.setMaximumWidth(56)
        r2.addWidget(self.q_mult_edit)

        r2.addWidget(QtWidgets.QLabel("Min:"))
        self.q_min_edit = QtWidgets.QLineEdit()
        self.q_min_edit.setToolTip("Optional minimum allowed numeric value (inclusive)")
        self.q_min_edit.setMaximumWidth(48)
        r2.addWidget(self.q_min_edit)

        r2.addWidget(QtWidgets.QLabel("Max:"))
        self.q_max_edit = QtWidgets.QLineEdit()
        self.q_max_edit.setToolTip("Optional maximum allowed numeric value (inclusive)")
        self.q_max_edit.setMaximumWidth(48)
        r2.addWidget(self.q_max_edit)
        lay.addLayout(r2)

        # Row 3: Quick rule buttons
        r3 = QtWidgets.QHBoxLayout()
        r3.setSpacing(4)
        btn_add_q = QtWidgets.QPushButton("+ Add Rule")
        btn_add_q.setToolTip("Add this attribute/domain check to the quick rules list below")
        btn_add_q.clicked.connect(self._add_quick_rule)
        r3.addWidget(btn_add_q)

        btn_del_q = QtWidgets.QPushButton("- Del")
        btn_del_q.setToolTip("Remove selected rule(s) from the quick rules list")
        btn_del_q.clicked.connect(self._remove_quick_rule)
        r3.addWidget(btn_del_q)

        btn_clear_q = QtWidgets.QPushButton("Clear")
        btn_clear_q.setToolTip("Remove all quick rules")
        btn_clear_q.clicked.connect(self._clear_quick_rules)
        r3.addWidget(btn_clear_q)

        r3.addStretch()

        btn_save_q = QtWidgets.QPushButton("Save JSON...")
        btn_save_q.setToolTip("Save the current quick rules list as a reusable .json schema template")
        btn_save_q.clicked.connect(self._save_quick_rules_json)
        r3.addWidget(btn_save_q)
        lay.addLayout(r3)

        # Quick rules list table
        self.quick_table = QtWidgets.QTableWidget()
        self.quick_table.setColumnCount(6)
        self.quick_table.setHorizontalHeaderLabels([
            "Layer", "Field", "Not NULL", "Allowed Domain", "Multiple Of", "Range [Min, Max]"
        ])
        self.quick_table.verticalHeader().setVisible(False)
        self.quick_table.setAlternatingRowColors(True)
        self.quick_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.quick_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._configure_table(self.quick_table)
        self.quick_table.setColumnWidth(0, 120)
        self.quick_table.setColumnWidth(1, 95)
        self.quick_table.setColumnWidth(2, 64)
        self.quick_table.setColumnWidth(3, 140)
        self.quick_table.setColumnWidth(4, 76)
        self.quick_table.setColumnWidth(5, 110)
        self.quick_table.setMinimumHeight(48)
        lay.addWidget(self.quick_table, 1)

    # ------------------------------------------------------------------
    # Template & Quick Rule Handlers
    # ------------------------------------------------------------------

    def _browse_template_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Schema Template or Reference Spatial File",
            "",
            "Templates & Spatial Files (*.json *.gpkg *.shp *.geojson);;JSON Templates (*.json);;All Files (*)",
        )
        if path:
            self._load_template_from_path(path)

    def _browse_template_gdb(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select Reference File Geodatabase (.gdb)"
        )
        if path:
            self._load_template_from_path(path)

    def _load_template_from_path(self, path: str):
        self.template_path_edit.setText(path)
        try:
            tpl = load_schema_template(path)
            self._loaded_template = tpl
            self._selected_template_layers = None
            self.btn_pair_layers.setEnabled(True)
            self._update_template_info_label(os.path.basename(path))
        except Exception as exc:
            self._loaded_template = None
            self._selected_template_layers = None
            self.btn_pair_layers.setEnabled(False)
            self.template_info_lbl.setText(f"Failed to load template: {exc}")
            QtWidgets.QMessageBox.warning(self, "Template Load Error", str(exc))

    def _update_template_info_label(self, source_label: str = ""):
        if not self._loaded_template:
            self.template_info_lbl.setText("No template loaded.")
            return
        all_layers = self._loaded_template.get("layers", [])
        n_total = len(all_layers)
        n_fields = sum(len(lspec.get("fields", [])) for lspec in all_layers)
        name = source_label or os.path.basename(self.template_path_edit.text().strip()) or "template"
        if self._selected_template_layers is None:
            self.template_info_lbl.setText(
                f"Loaded '{name}': {n_total} layer(s), {n_fields} field(s) (all selected)."
            )
        else:
            n_sel = len(self._selected_template_layers)
            n_paired = sum(1 for v in self._selected_template_layers.values() if v)
            pair_note = f", {n_paired} custom-paired" if n_paired else ""
            self.template_info_lbl.setText(
                f"Loaded '{name}': {n_sel}/{n_total} layer(s) selected{pair_note}."
            )

    def _open_layer_pairing_dialog(self):
        if not self._loaded_template:
            return
        dlg = TemplateLayerMappingDialog(
            template_layers=self._loaded_template.get("layers", []),
            audited_layer_names=sorted(self._records_by_layer.keys()),
            current_selection=self._selected_template_layers,
            parent=self,
        )
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self._selected_template_layers = dlg.get_selection()
            self._update_template_info_label()

    def _export_starter_template(self):
        if not self._audit_records:
            QtWidgets.QMessageBox.information(self, "No Audited Layers", "Run Tab 1 Data Audit first.")
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save Starter Schema Template JSON",
            "topoaudit_schema_template.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        tpl = build_schema_template_from_records(
            self._audit_records,
            strict_extra_layers=self.strict_extra_cb.isChecked(),
            include_srid=True,
        )
        save_schema_template(tpl, path)
        self._load_template_from_path(path)
        QtWidgets.QMessageBox.information(
            self,
            "Template Exported",
            f"Saved starter schema template to:\n{path}\n\n"
            "You can edit this JSON to add 'not_null', 'allowed_values', 'multiple_of', "
            "'min_value', or 'max_value' rules on any field.",
        )

    def _on_quick_layer_changed(self, layer_name: str):
        self.q_field_combo.clear()
        rec = self._records_by_layer.get(layer_name)
        if not rec:
            return
        for f in rec.fields_info or []:
            fname = str(f.get("name", "")).strip()
            if fname:
                self.q_field_combo.addItem(fname)

    def _add_quick_rule(self):
        lname = self.q_layer_combo.currentText().strip()
        fname = self.q_field_combo.currentText().strip()
        if not lname or not fname:
            return

        not_null = self.q_not_null_cb.isChecked()
        dom_txt = self.q_domain_edit.text().strip()
        allowed = [v.strip() for v in dom_txt.split(",") if v.strip()] if dom_txt else None

        mult_val = None
        if self.q_mult_edit.text().strip():
            try:
                mult_val = float(self.q_mult_edit.text().strip())
                if mult_val <= 0:
                    raise ValueError("Multiple must be > 0")
            except ValueError as exc:
                QtWidgets.QMessageBox.warning(self, "Invalid Interval", str(exc))
                return

        min_val = None
        if self.q_min_edit.text().strip():
            try:
                min_val = float(self.q_min_edit.text().strip())
            except ValueError:
                QtWidgets.QMessageBox.warning(self, "Invalid Min", "Min must be a valid number.")
                return

        max_val = None
        if self.q_max_edit.text().strip():
            try:
                max_val = float(self.q_max_edit.text().strip())
            except ValueError:
                QtWidgets.QMessageBox.warning(self, "Invalid Max", "Max must be a valid number.")
                return

        if not not_null and not allowed and mult_val is None and min_val is None and max_val is None:
            QtWidgets.QMessageBox.information(
                self, "No Check Selected", "Enable at least one check (Not NULL, Domain, Step, or Min/Max)."
            )
            return

        self._quick_rules.append({
            "layer_name": lname,
            "field_name": fname,
            "not_null": not_null,
            "allowed_values": allowed,
            "multiple_of": mult_val,
            "min_value": min_val,
            "max_value": max_val,
        })
        self._refresh_quick_table()

    def _remove_quick_rule(self):
        rows = sorted({idx.row() for idx in self.quick_table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self._quick_rules):
                self._quick_rules.pop(r)
        self._refresh_quick_table()

    def _clear_quick_rules(self):
        self._quick_rules.clear()
        self._refresh_quick_table()

    def _refresh_quick_table(self):
        self.quick_table.setRowCount(len(self._quick_rules))
        for r, qr in enumerate(self._quick_rules):
            dom_s = ", ".join(qr["allowed_values"]) if qr.get("allowed_values") else "-"
            mult_s = f"{qr['multiple_of']:g}" if qr.get("multiple_of") is not None else "-"
            if qr.get("min_value") is not None or qr.get("max_value") is not None:
                lo = f"{qr['min_value']:g}" if qr.get("min_value") is not None else "-inf"
                hi = f"{qr['max_value']:g}" if qr.get("max_value") is not None else "+inf"
                rng_s = f"[{lo}, {hi}]"
            else:
                rng_s = "-"
            vals = [
                qr["layer_name"],
                qr["field_name"],
                "YES" if qr.get("not_null") else "NO",
                dom_s,
                mult_s,
                rng_s,
            ]
            for c, txt in enumerate(vals):
                self.quick_table.setItem(r, c, QtWidgets.QTableWidgetItem(txt))

    def _build_template_from_quick_rules(self) -> Dict[str, Any]:
        layers_map: Dict[str, List[Dict[str, Any]]] = {}
        for qr in self._quick_rules:
            fspec: Dict[str, Any] = {
                "name": qr["field_name"],
                "required": True,
                "not_null": bool(qr.get("not_null", False)),
            }
            if qr.get("allowed_values"):
                fspec["allowed_values"] = list(qr["allowed_values"])
            if qr.get("multiple_of") is not None:
                fspec["multiple_of"] = qr["multiple_of"]
            if qr.get("min_value") is not None:
                fspec["min_value"] = qr["min_value"]
            if qr.get("max_value") is not None:
                fspec["max_value"] = qr["max_value"]
            layers_map.setdefault(qr["layer_name"], []).append(fspec)

        return {
            "schema_version": "1.0",
            "description": "TopoAudit Quick Attribute & Domain Rules",
            "strict_extra_layers": False,
            "layers": [
                {"layer_name": lname, "required": True, "fields": fspecs}
                for lname, fspecs in layers_map.items()
            ],
        }

    def _save_quick_rules_json(self):
        if not self._quick_rules:
            QtWidgets.QMessageBox.information(self, "No Rules", "Add at least one quick rule first.")
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Quick Rules as Schema Template JSON", "domain_rules.json", "JSON Files (*.json)"
        )
        if not path:
            return
        tpl = self._build_template_from_quick_rules()
        save_schema_template(tpl, path)
        QtWidgets.QMessageBox.information(self, "Saved", f"Saved schema & domain rules to:\n{path}")

    # ------------------------------------------------------------------
    # Validation Execution & Results
    # ------------------------------------------------------------------

    def _request_cancel(self):
        self._cancel_requested = True
        self.status_lbl.setText("Stopping...")

    def _clear_loaded_template(self):
        self._loaded_template = None
        self._selected_template_layers = None
        self.template_path_edit.clear()
        self.btn_pair_layers.setEnabled(False)
        self.template_info_lbl.setText("No template loaded.")

    def _clear_results(self):
        self._issues.clear()
        self._displayed_issues.clear()
        self.btn_export_xlsx.setEnabled(False)
        self.btn_export_csv.setEnabled(False)
        self._populate_results_table()
        self.status_lbl.setText("Results cleared.")

    def _run_validation(self):
        if not self._audit_records:
            QtWidgets.QMessageBox.information(self, "No Audited Layers", "Run Tab 1 Data Audit first.")
            return

        path = self.template_path_edit.text().strip()
        if self._loaded_template is None and path:
            self._load_template_from_path(path)

        has_template = self._loaded_template is not None
        has_quick = len(self._quick_rules) > 0

        if not has_template and not has_quick:
            QtWidgets.QMessageBox.information(
                self,
                "Nothing to Validate",
                "Load a Template (JSON / GPKG / GDB) and/or add Quick Attribute & Domain Rules first.",
            )
            return

        self._cancel_requested = False
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)

        def _on_prog(pct: int, msg: str):
            self.progress_bar.setValue(pct)
            self.status_lbl.setText(msg)
            QtWidgets.QApplication.processEvents()

        combined_issues: List[SchemaValidationIssue] = []
        try:
            # 1. Template Comparison (if loaded)
            if has_template:
                template = dict(self._loaded_template)
                template["strict_extra_layers"] = self.strict_extra_cb.isChecked()
                template["only_audited_layers"] = self.only_audited_cb.isChecked()
                if self._selected_template_layers is not None:
                    filtered_specs = []
                    for lspec in self._loaded_template.get("layers", []):
                        lname = str(lspec.get("layer_name", "")).strip()
                        if lname in self._selected_template_layers:
                            spec_copy = dict(lspec)
                            paired_target = self._selected_template_layers[lname]
                            if paired_target:
                                spec_copy["target_layer"] = paired_target
                            filtered_specs.append(spec_copy)
                    template["layers"] = filtered_specs

                tpl_issues = validate_schema_and_domains(
                    self._audit_records,
                    template,
                    progress_cb=(lambda p, m: _on_prog(int(p * 0.5) if has_quick else p, m)),
                    cancel_check=lambda: self._cancel_requested,
                )
                combined_issues.extend(tpl_issues)

            # 2. Quick Attribute & Domain Rules (if added)
            if has_quick and not self._cancel_requested:
                quick_tpl = self._build_template_from_quick_rules()
                q_issues = validate_schema_and_domains(
                    self._audit_records,
                    quick_tpl,
                    progress_cb=(lambda p, m: _on_prog(50 + int(p * 0.5) if has_template else p, m)),
                    cancel_check=lambda: self._cancel_requested,
                )
                combined_issues.extend(q_issues)

            self._issues = combined_issues
            parts_ran = []
            if has_template:
                parts_ran.append("Template")
            if has_quick:
                parts_ran.append(f"{len(self._quick_rules)} Quick Rule(s)")
            self.status_lbl.setText(
                f"Done ({' + '.join(parts_ran)}): {len(self._issues):,} issue(s). "
                "Double-click a DOMAIN row to select & zoom violating features in QGIS."
            )
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Validation Error", str(exc))
            self._issues = []
        finally:
            self.btn_run.setEnabled(True)
            self.btn_stop.setEnabled(False)
            self.progress_bar.setVisible(False)

        self.btn_export_xlsx.setEnabled(len(self._issues) > 0)
        self.btn_export_csv.setEnabled(len(self._issues) > 0)
        self._populate_results_table()

    def _populate_results_table(self):
        pal = get_theme_palette(self)
        scope_filter = self.filter_scope_combo.currentText()
        sev_filter = self.filter_sev_combo.currentText()
        search_txt = self.filter_search.text().strip().lower()

        filtered: List[SchemaValidationIssue] = []
        n_schema = 0
        n_domain = 0
        for iss in self._issues:
            if iss.scope == "DOMAIN":
                n_domain += 1
            else:
                n_schema += 1

            if scope_filter != "All Scope" and iss.scope != scope_filter:
                continue
            if sev_filter != "All Severity" and iss.severity != sev_filter:
                continue
            if search_txt:
                hay = f"{iss.scope} {iss.layer_name} {iss.field_name} {iss.check_type} {iss.description}".lower()
                if search_txt not in hay:
                    continue
            filtered.append(iss)

        self._displayed_issues = filtered
        self.summary_lbl.setText(
            f"Issues: {len(self._issues):,}  |  Schema: {n_schema:,}  |  Domain: {n_domain:,}"
        )

        self.results_table.setSortingEnabled(False)
        self.results_table.setRowCount(len(filtered))

        sev_colors = {
            "CRITICAL": QtGui.QColor(pal["kpi_err_crit"]),
            "WARNING": QtGui.QColor(pal["kpi_err_warn"]),
            "INFO": QtGui.QColor(pal["kpi_sources"]),
        }
        scope_colors = {
            "SCHEMA": QtGui.QColor(pal["kpi_layers"]),
            "DOMAIN": QtGui.QColor(pal["kpi_features"]),
        }

        for r, iss in enumerate(filtered):
            vals = [
                str(r + 1),
                iss.scope,
                iss.layer_name,
                iss.field_name,
                iss.check_type,
                iss.severity,
                f"{iss.affected_count:,}",
                iss.sample_fids,
                iss.description,
            ]
            for c, txt in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(txt)
                if c == 0:
                    item.setData(QtCore.Qt.UserRole, iss)
                elif c == 1 and iss.scope in scope_colors:
                    item.setForeground(scope_colors[iss.scope])
                    fnt = item.font()
                    fnt.setBold(True)
                    item.setFont(fnt)
                elif c == 5 and iss.severity in sev_colors:
                    item.setForeground(sev_colors[iss.severity])
                    fnt = item.font()
                    fnt.setBold(True)
                    item.setFont(fnt)
                self.results_table.setItem(r, c, item)

        self.results_table.setSortingEnabled(True)

    def _issue_at_row(self, row: int) -> Optional[SchemaValidationIssue]:
        if row < 0 or row >= self.results_table.rowCount():
            return None
        item = self.results_table.item(row, 0)
        if item is not None:
            iss = item.data(QtCore.Qt.UserRole)
            if isinstance(iss, SchemaValidationIssue):
                return iss
        return None

    def _select_violating_features(self, iss: SchemaValidationIssue, zoom: bool = True):
        if iss.scope != "DOMAIN" or not iss.violating_fids:
            return
        project = QgsProject.instance()
        target_lyr: Optional[QgsVectorLayer] = None
        if project:
            for lyr in project.mapLayers().values():
                if isinstance(lyr, QgsVectorLayer) and lyr.isValid() and lyr.name() == iss.layer_name:
                    target_lyr = lyr
                    break
        if target_lyr is None:
            QtWidgets.QMessageBox.information(
                self,
                "Layer Not in Map",
                f"Layer '{iss.layer_name}' is not currently loaded in the active QGIS project.\n"
                "Load it to the Map Canvas from Tab 1 Data Audit to select & zoom violating features.",
            )
            return
        target_lyr.selectByIds(iss.violating_fids)
        if zoom and self._iface is not None:
            canvas = self._iface.mapCanvas()
            if canvas is not None:
                canvas.zoomToSelected(target_lyr)
                canvas.refresh()
        capped = " (first 1,000)" if iss.affected_count > len(iss.violating_fids) else ""
        self.status_lbl.setText(
            f"Selected {len(iss.violating_fids):,}{capped} violating feature(s) on '{iss.layer_name}'."
        )

    def _on_result_row_double_clicked(self, row: int, _col: int):
        iss = self._issue_at_row(row)
        if iss is not None and iss.scope == "DOMAIN" and iss.violating_fids:
            self._select_violating_features(iss, zoom=True)

    def _on_results_context_menu(self, pos: QtCore.QPoint):
        row = self.results_table.rowAt(pos.y())
        iss = self._issue_at_row(row)
        if iss is None:
            return
        menu = QtWidgets.QMenu(self)
        if iss.scope == "DOMAIN" and iss.violating_fids:
            act_zoom = menu.addAction(
                f"Select && Zoom {len(iss.violating_fids):,} Violating Feature(s) on Map"
            )
            act_zoom.triggered.connect(lambda: self._select_violating_features(iss, zoom=True))
            act_sel = menu.addAction("Select Violating Feature(s) Only (No Zoom)")
            act_sel.triggered.connect(lambda: self._select_violating_features(iss, zoom=False))
        act_copy = menu.addAction("Copy Sample FIDs")
        act_copy.triggered.connect(
            lambda: QtWidgets.QApplication.clipboard().setText(iss.sample_fids or "")
        )
        menu.exec(self.results_table.viewport().mapToGlobal(pos))

    def _export_excel(self):
        if not self._issues:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Schema & Domain QC Report", "TopoAudit_Schema_QC.xlsx", "Excel Files (*.xlsx)"
        )
        if not path:
            return
        try:
            export_schema_issues_excel(self._issues, path)
            QtWidgets.QMessageBox.information(self, "Exported", f"Excel report saved to:\n{path}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Export Error", str(exc))

    def _export_csv(self):
        if not self._issues:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Schema & Domain QC Report", "TopoAudit_Schema_QC.csv", "CSV Files (*.csv)"
        )
        if not path:
            return
        try:
            export_schema_issues_csv(self._issues, path)
            QtWidgets.QMessageBox.information(self, "Exported", f"CSV report saved to:\n{path}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Export Error", str(exc))


class TemplateLayerMappingDialog(QtWidgets.QDialog):
    """Select specific layers inside a template (.json/.gpkg/.gdb) and optionally pair renamed audited layers."""

    def __init__(
        self,
        template_layers: List[Dict[str, Any]],
        audited_layer_names: List[str],
        current_selection: Optional[Dict[str, str]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Select & Pair Template Layers")
        self.resize(620, 440)
        self.setMinimumSize(460, 320)

        self._template_layers = list(template_layers)
        self._audited_names = list(audited_layer_names)
        self._audited_lower = {n.lower(): n for n in self._audited_names}
        self._current_selection = current_selection
        self._row_combos: List[QtWidgets.QComboBox] = []

        self._init_ui()

    def _init_ui(self):
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        info = QtWidgets.QLabel(
            "Check the template layer(s) to validate. If your audited layer was renamed in QGIS "
            "(e.g. Contours_25K vs Contours), select the matching Audited Layer in the right column."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        # Quick action buttons
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(4)
        btn_all = QtWidgets.QPushButton("Check All")
        btn_all.setToolTip("Select all layers in the template")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        bar.addWidget(btn_all)

        btn_none = QtWidgets.QPushButton("Uncheck All")
        btn_none.setToolTip("Uncheck all template layers")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        bar.addWidget(btn_none)

        btn_matched = QtWidgets.QPushButton("Check Matched Only")
        btn_matched.setToolTip("Only check template layers that have a matching or explicitly paired audited layer")
        btn_matched.clicked.connect(self._check_matched_only)
        bar.addWidget(btn_matched)

        bar.addStretch()
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Filter template layer...")
        self.search_edit.setToolTip("Filter the template layer list by name")
        self.search_edit.setMaximumWidth(180)
        self.search_edit.textChanged.connect(self._filter_rows)
        bar.addWidget(self.search_edit)
        lay.addLayout(bar)

        # Pairing table
        self.table = QtWidgets.QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels([
            "On", "Template Layer (Schema)", "Audited Layer (Target)"
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.table.setColumnWidth(0, 38)
        self.table.setColumnWidth(1, 260)

        self.table.setRowCount(len(self._template_layers))
        self._row_combos.clear()
        for r, lspec in enumerate(self._template_layers):
            lname = str(lspec.get("layer_name", "")).strip()
            gcat = str(lspec.get("geom_category", "") or "-")
            nf = len(lspec.get("fields", []))

            chk_item = QtWidgets.QTableWidgetItem("")
            chk_item.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
            is_checked = True if self._current_selection is None else (lname in self._current_selection)
            chk_item.setCheckState(QtCore.Qt.Checked if is_checked else QtCore.Qt.Unchecked)
            chk_item.setData(QtCore.Qt.UserRole, lname)
            self.table.setItem(r, 0, chk_item)

            lbl_item = QtWidgets.QTableWidgetItem(f"{lname}  [{gcat}, {nf} fields]")
            lbl_item.setData(QtCore.Qt.UserRole, lname)
            self.table.setItem(r, 1, lbl_item)

            cb = QtWidgets.QComboBox()
            cb.setToolTip("Leave as (Auto / Same Name) or pick a renamed audited layer from Tab 1")
            cb.addItem("(Auto / Same Name)", "")
            for aname in self._audited_names:
                cb.addItem(aname, aname)
            if self._current_selection and lname in self._current_selection and self._current_selection[lname]:
                idx = cb.findData(self._current_selection[lname])
                if idx >= 0:
                    cb.setCurrentIndex(idx)
            elif lname.lower() in self._audited_lower:
                # Visually select exact name match so paired target is immediately clear
                idx = cb.findData(self._audited_lower[lname.lower()])
                if idx >= 0:
                    cb.setCurrentIndex(idx)
            self.table.setCellWidget(r, 2, cb)
            self._row_combos.append(cb)

        lay.addWidget(self.table, 1)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _set_all_checked(self, checked: bool):
        state = QtCore.Qt.Checked if checked else QtCore.Qt.Unchecked
        for r in range(self.table.rowCount()):
            if not self.table.isRowHidden(r):
                item = self.table.item(r, 0)
                if item:
                    item.setCheckState(state)

    def _check_matched_only(self):
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if not item:
                continue
            lname = str(item.data(QtCore.Qt.UserRole) or "")
            cb = self._row_combos[r]
            paired = str(cb.currentData() or "")
            if not paired and lname.lower() in self._audited_lower:
                matched_name = self._audited_lower[lname.lower()]
                idx = cb.findData(matched_name)
                if idx >= 0:
                    cb.setCurrentIndex(idx)
                    paired = matched_name
            has_match = bool(paired) or (lname.lower() in self._audited_lower)
            item.setCheckState(QtCore.Qt.Checked if has_match else QtCore.Qt.Unchecked)

    def _filter_rows(self, text: str):
        q = text.strip().lower()
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 1)
            show = (not q) or (item is not None and q in item.text().lower())
            self.table.setRowHidden(r, not show)

    def get_selection(self) -> Dict[str, str]:
        """Return {template_layer_name: paired_audited_layer_name_or_empty} for all checked rows."""
        sel: Dict[str, str] = {}
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.checkState() == QtCore.Qt.Checked:
                lname = str(item.data(QtCore.Qt.UserRole) or "")
                paired = str(self._row_combos[r].currentData() or "")
                sel[lname] = paired
        return sel


class SchemaReportDialog(QtWidgets.QDialog):
    """Read-only structural Schema Validation Report dialog opened from Tab 1 Data Audit."""

    def __init__(self, issues: List[SchemaValidationIssue], template_label: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(
            f"TopoAudit — Schema Validation Report ({template_label})" if template_label
            else "TopoAudit — Schema Validation Report"
        )
        self.resize(840, 500)
        self.setMinimumSize(620, 380)
        self._issues = list(issues)
        self._init_ui()

    def _init_ui(self):
        pal = get_theme_palette(self)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        n_crit = sum(1 for i in self._issues if i.severity == "CRITICAL")
        n_warn = sum(1 for i in self._issues if i.severity == "WARNING")
        n_info = sum(1 for i in self._issues if i.severity == "INFO")

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        lbl = QtWidgets.QLabel(
            f"Schema Issues: {len(self._issues):,}  |  Critical: {n_crit:,}  |  Warning: {n_warn:,}  |  Info: {n_info:,}"
        )
        lbl.setStyleSheet("font-weight: bold;")
        top.addWidget(lbl)
        top.addStretch()

        self.sev_combo = QtWidgets.QComboBox()
        self.sev_combo.setToolTip("Filter schema issues by severity")
        self.sev_combo.addItems(["All Severity", "CRITICAL", "WARNING", "INFO"])
        self.sev_combo.currentIndexChanged.connect(self._populate)
        top.addWidget(self.sev_combo)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Filter source, layer, field...")
        self.search_edit.setToolTip("Filter schema issues by source, layer name, field name, or check type")
        self.search_edit.setMaximumWidth(200)
        self.search_edit.textChanged.connect(self._populate)
        top.addWidget(self.search_edit)

        btn_xlsx = QtWidgets.QPushButton("Excel")
        btn_xlsx.setToolTip("Export Schema Validation Report to Excel (.xlsx)")
        btn_xlsx.setEnabled(len(self._issues) > 0)
        btn_xlsx.clicked.connect(self._export_excel)
        top.addWidget(btn_xlsx)

        btn_csv = QtWidgets.QPushButton("CSV")
        btn_csv.setToolTip("Export Schema Validation Report to CSV (.csv)")
        btn_csv.setEnabled(len(self._issues) > 0)
        btn_csv.clicked.connect(self._export_csv)
        top.addWidget(btn_csv)
        lay.addLayout(top)

        self.table = QtWidgets.QTableWidget()
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels([
            "No", "Source", "Layer", "Field", "Check Type", "Severity", "Description"
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSortingEnabled(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QtWidgets.QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.table.setColumnWidth(0, 40)
        self.table.setColumnWidth(1, 140)
        self.table.setColumnWidth(2, 130)
        self.table.setColumnWidth(3, 110)
        self.table.setColumnWidth(4, 125)
        self.table.setColumnWidth(5, 76)
        lay.addWidget(self.table, 1)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch()
        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        lay.addLayout(btn_row)

        self._pal = pal
        self._populate()

    def _populate(self):
        sev = self.sev_combo.currentText()
        q = self.search_edit.text().strip().lower()
        rows = []
        for iss in self._issues:
            if sev != "All Severity" and iss.severity != sev:
                continue
            if q:
                hay = f"{iss.source_name} {iss.layer_name} {iss.field_name} {iss.check_type} {iss.description}".lower()
                if q not in hay:
                    continue
            rows.append(iss)

        sev_colors = {
            "CRITICAL": QtGui.QColor(self._pal["kpi_err_crit"]),
            "WARNING": QtGui.QColor(self._pal["kpi_err_warn"]),
            "INFO": QtGui.QColor(self._pal["kpi_sources"]),
        }
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for r, iss in enumerate(rows):
            vals = [
                str(r + 1),
                iss.source_name or "-",
                iss.layer_name,
                iss.field_name,
                iss.check_type,
                iss.severity,
                iss.description,
            ]
            for c, txt in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(txt)
                if c == 5 and iss.severity in sev_colors:
                    item.setForeground(sev_colors[iss.severity])
                    fnt = item.font()
                    fnt.setBold(True)
                    item.setFont(fnt)
                self.table.setItem(r, c, item)
        self.table.setSortingEnabled(True)

    def _export_excel(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Schema Report Excel", "TopoAudit_Schema_Report.xlsx", "Excel Files (*.xlsx)"
        )
        if not path:
            return
        try:
            export_schema_issues_excel(self._issues, path)
            QtWidgets.QMessageBox.information(self, "Exported", f"Excel report saved to:\n{path}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Export Error", str(exc))

    def _export_csv(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Schema Report CSV", "TopoAudit_Schema_Report.csv", "CSV Files (*.csv)"
        )
        if not path:
            return
        try:
            export_schema_issues_csv(self._issues, path)
            QtWidgets.QMessageBox.information(self, "Exported", f"CSV report saved to:\n{path}")
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Export Error", str(exc))


class SchemaValidatorDialog(QtWidgets.QDialog):
    """Optional standalone dialog wrapper around SchemaValidatorWidget."""

    def __init__(self, audit_records: List[AuditRecord], parent=None):
        super().__init__(parent)
        self.setWindowTitle("TopoAudit — Schema & Domain Validator")
        self.resize(860, 620)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.widget = SchemaValidatorWidget(audit_records, parent=self)
        lay.addWidget(self.widget, 1)
        # Expose inner widget controls for convenience
        self.q_layer_combo = self.widget.q_layer_combo
        self.q_field_combo = self.widget.q_field_combo
        self.q_mult_edit = self.widget.q_mult_edit
        self._quick_rules = self.widget._quick_rules
        self._add_quick_rule = self.widget._add_quick_rule
