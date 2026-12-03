"""
ui/dialogs.py
Dialogs for TopoAudit:
- FieldDetailDialog: inspects layer attribute schema
- AddRuleDialog: dynamically populated from RuleRegistry.all_metadata()
"""

from typing import Any, Dict, List

from qgis.PyQt import QtCore, QtWidgets

from ..core.models import TopologyRule
from ..topology import RuleRegistry


class FieldDetailDialog(QtWidgets.QDialog):
    """Pop-up dialog displaying attribute field definitions for a layer."""

    def __init__(self, layer_name: str, fields_info: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Attribute Schema: {layer_name}")
        self.resize(560, 420)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        lbl = QtWidgets.QLabel(f"<b>{layer_name}</b> — {len(fields_info)} attribute fields")
        layout.addWidget(lbl)

        table = QtWidgets.QTableWidget()
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["No", "Field Name", "Type", "Length / Precision"])
        table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setRowCount(len(fields_info))

        for idx, f in enumerate(fields_info):
            no_item = QtWidgets.QTableWidgetItem(str(idx + 1))
            no_item.setTextAlignment(QtCore.Qt.AlignCenter)
            table.setItem(idx, 0, no_item)
            table.setItem(idx, 1, QtWidgets.QTableWidgetItem(str(f.get("name", ""))))
            table.setItem(idx, 2, QtWidgets.QTableWidgetItem(str(f.get("type", ""))))
            w, p = f.get("width", 0), f.get("precision", 0)
            lp_item = QtWidgets.QTableWidgetItem(f"{w}" if p == 0 else f"{w},{p}")
            lp_item.setTextAlignment(QtCore.Qt.AlignCenter)
            table.setItem(idx, 3, lp_item)

        table.setColumnWidth(0, 48)
        table.setColumnWidth(2, 130)
        table.setColumnWidth(3, 120)
        layout.addWidget(table)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch()
        close_btn = QtWidgets.QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class AddRuleDialog(QtWidgets.QDialog):
    """
    Dialog to add a topology rule manually.
    Dynamically reads all registered rules from RuleRegistry so newly added rules
    automatically appear with proper geometry-type filtering.
    """

    def __init__(self, layers_metadata: Dict[str, Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Topology Rule")
        self.resize(560, 400)
        self.layers_metadata = layers_metadata
        self.rule_metas = sorted(
            RuleRegistry.all_metadata(),
            key=lambda m: (m.category, m.display_name),
        )
        self._init_ui()

    def _init_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self.hint_lbl = QtWidgets.QLabel()
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setStyleSheet(
            "background-color: #EFF6FF; color: #1E40AF; border: 1px solid #BFDBFE; "
            "border-radius: 6px; padding: 8px 10px; font-size: 9pt;"
        )
        layout.addWidget(self.hint_lbl)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        self.rule_combo = QtWidgets.QComboBox()
        for meta in self.rule_metas:
            self.rule_combo.addItem(meta.display_name, meta)
        self.rule_combo.currentIndexChanged.connect(self._on_rule_changed)
        form.addRow("Topology Rule:", self.rule_combo)

        self.target_combo = QtWidgets.QComboBox()
        form.addRow("Target Layer (A):", self.target_combo)

        self.ref_combo = QtWidgets.QComboBox()
        form.addRow("Reference Layer (B):", self.ref_combo)

        self.tol_spin = QtWidgets.QDoubleSpinBox()
        self.tol_spin.setRange(0.0, 1000.0)
        self.tol_spin.setDecimals(4)
        self.tol_spin.setSingleStep(0.001)
        self.tol_spin.setSuffix(" m")
        form.addRow("Tolerance:", self.tol_spin)

        self.severity_combo = QtWidgets.QComboBox()
        self.severity_combo.addItems(["CRITICAL", "WARNING", "INFO"])
        form.addRow("Severity:", self.severity_combo)

        layout.addLayout(form)

        self.warn_lbl = QtWidgets.QLabel()
        self.warn_lbl.setWordWrap(True)
        self.warn_lbl.setStyleSheet(
            "background-color: #FEF2F2; color: #B91C1C; border: 1px solid #FECACA; "
            "border-radius: 5px; padding: 6px 10px; font-weight: bold;"
        )
        self.warn_lbl.setVisible(False)
        layout.addWidget(self.warn_lbl)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QtWidgets.QPushButton("Add Rule")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.ok_btn)
        layout.addLayout(btn_row)

        self._on_rule_changed()

    def _on_rule_changed(self):
        meta = self.rule_combo.currentData()
        if meta is None:
            return

        self.hint_lbl.setText(meta.description or meta.display_name)
        self.tol_spin.setValue(meta.default_tolerance)
        self.severity_combo.setCurrentText(meta.default_severity)

        # Populate Target Layer (A)
        self.target_combo.clear()
        eligible_a = [
            (name, info)
            for name, info in sorted(self.layers_metadata.items())
            if info.get("category") != "TABLE"
            and (info.get("category") in meta.target_categories or info.get("category") == "UNKNOWN")
        ]
        if eligible_a:
            for name, info in eligible_a:
                self.target_combo.addItem(f"{name}  [{info.get('geom_type', '')}]", name)
            self.target_combo.setEnabled(True)
        else:
            self.target_combo.addItem("(No compatible target layer available)", None)
            self.target_combo.setEnabled(False)

        # Populate Reference Layer (B)
        self.ref_combo.clear()
        has_valid_ref = True
        if meta.ref_categories:
            eligible_b = [
                (name, info)
                for name, info in sorted(self.layers_metadata.items())
                if info.get("category") != "TABLE"
                and (info.get("category") in meta.ref_categories or info.get("category") == "UNKNOWN")
            ]
            if eligible_b:
                for name, info in eligible_b:
                    self.ref_combo.addItem(f"{name}  [{info.get('geom_type', '')}]", name)
                self.ref_combo.setEnabled(True)
            else:
                self.ref_combo.addItem("(No compatible reference layer available)", None)
                self.ref_combo.setEnabled(False)
                has_valid_ref = False
        else:
            self.ref_combo.addItem("(Not used — Intra-Layer)", None)
            self.ref_combo.setEnabled(False)

        if not eligible_a:
            self.warn_lbl.setText(f"No layers matching required type: {', '.join(meta.target_categories)}")
            self.warn_lbl.setVisible(True)
            self.ok_btn.setEnabled(False)
        elif meta.ref_categories and not has_valid_ref:
            self.warn_lbl.setText(f"No reference layers matching: {', '.join(meta.ref_categories)}")
            self.warn_lbl.setVisible(True)
            self.ok_btn.setEnabled(False)
        else:
            self.warn_lbl.setVisible(False)
            self.ok_btn.setEnabled(True)

    def accept(self):
        target = self.target_combo.currentData()
        meta = self.rule_combo.currentData()
        if not target:
            QtWidgets.QMessageBox.warning(self, "Warning", "Please select a valid target layer.")
            return
        if meta and meta.ref_categories:
            ref = self.ref_combo.currentData()
            if not ref:
                QtWidgets.QMessageBox.warning(self, "Warning", "Please select a valid reference layer.")
                return
            if ref == target:
                QtWidgets.QMessageBox.warning(self, "Warning", "Target and reference layers must be different.")
                return
        super().accept()

    def get_rule(self, rule_id: str) -> TopologyRule:
        meta = self.rule_combo.currentData()
        target = self.target_combo.currentData()
        ref = self.ref_combo.currentData() if self.ref_combo.isEnabled() else None
        geom_type = self.layers_metadata.get(target, {}).get("geom_type", "Unknown")
        return TopologyRule(
            rule_id=rule_id,
            rule_type=meta.code,
            target_layer=target,
            reference_layer=ref,
            target_geom_type=geom_type,
            tolerance=self.tol_spin.value(),
            severity=self.severity_combo.currentText(),
            enabled=True,
        )
