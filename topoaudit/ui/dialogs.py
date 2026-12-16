"""
ui/dialogs.py
Dialogs for TopoAudit:
- FieldDetailDialog: inspects layer attribute schema
- AddRuleDialog: multi-select Topology Rules & Target Layers with live vector
  illustrations, bidirectional geometry cascading filter, and auto-pairing.
"""

from typing import Any, Dict, List, Optional, Set, Tuple

from qgis.PyQt import QtCore, QtGui, QtWidgets

from ..core.crs_utils import MEASUREMENT_CRS_PRESETS
from ..core.models import TopologyRule
from ..topology import RuleRegistry
from ..topology.base_rule import RuleMetadata
from .rule_illustrations import RuleIllustrationWidget
from .theme import get_theme_palette


class MultiSelectFieldButton(QtWidgets.QToolButton):
    """
    Compact multi-select dropdown button with an embedded checkable field list.
    Allows checking multiple attribute fields in one popup without closing on each click.
    """

    selectionChanged = QtCore.pyqtSignal(str)

    def __init__(
        self,
        available_fields: List[str],
        selected_csv: str = "",
        placeholder: str = "Select attribute field(s)...",
        parent=None,
    ):
        super().__init__(parent)
        self._placeholder = placeholder
        self._syncing = False

        pal = get_theme_palette(self)
        self.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.setStyleSheet(
            f"QToolButton {{ text-align: left; padding: 4px 20px 4px 8px; "
            f"border: 1px solid {pal['toolbtn_border']}; border-radius: 3px; "
            f"background: {pal['toolbtn_bg']}; color: {pal['toolbtn_fg']}; }}"
            "QToolButton:hover { border-color: #0284C7; }"
        )

        self._menu = QtWidgets.QMenu(self)
        container = QtWidgets.QWidget(self._menu)
        v_lay = QtWidgets.QVBoxLayout(container)
        v_lay.setContentsMargins(6, 6, 6, 6)
        v_lay.setSpacing(4)

        self._search = QtWidgets.QLineEdit()
        self._search.setPlaceholderText("Filter fields...")
        self._search.textChanged.connect(self._filter_items)
        v_lay.addWidget(self._search)

        self._list = QtWidgets.QListWidget()
        self._list.setMinimumWidth(230)
        self._list.setMaximumHeight(190)
        self._list.setAlternatingRowColors(True)
        self._list.itemChanged.connect(self._on_item_changed)
        v_lay.addWidget(self._list)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(4)
        self._clear_btn = QtWidgets.QPushButton("Clear")
        self._clear_btn.clicked.connect(self.clear_selection)
        btn_row.addWidget(self._clear_btn)
        btn_row.addStretch()
        done_btn = QtWidgets.QPushButton("Done")
        done_btn.clicked.connect(self._menu.close)
        btn_row.addWidget(done_btn)
        v_lay.addLayout(btn_row)

        act = QtWidgets.QWidgetAction(self._menu)
        act.setDefaultWidget(container)
        self._menu.addAction(act)
        self.setMenu(self._menu)

        self.set_fields(available_fields, selected_csv)

    def set_fields(self, available_fields: List[str], selected_csv: str = ""):
        selected_set = {s.strip().lower() for s in (selected_csv or "").split(",") if s.strip()}
        self._syncing = True
        try:
            self._list.clear()
            for fname in available_fields:
                it = QtWidgets.QListWidgetItem(fname)
                it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
                it.setCheckState(
                    QtCore.Qt.Checked if fname.lower() in selected_set else QtCore.Qt.Unchecked
                )
                self._list.addItem(it)
            if not available_fields:
                it = QtWidgets.QListWidgetItem("(No attribute fields found)")
                it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEnabled)
                self._list.addItem(it)
        finally:
            self._syncing = False
        self._update_label()

    def selected_fields(self) -> List[str]:
        res: List[str] = []
        for i in range(self._list.count()):
            it = self._list.item(i)
            if (it.flags() & QtCore.Qt.ItemIsEnabled) and it.checkState() == QtCore.Qt.Checked:
                res.append(it.text())
        return res

    def selected_csv(self) -> str:
        return ", ".join(self.selected_fields())

    def clear_selection(self):
        self._syncing = True
        try:
            for i in range(self._list.count()):
                it = self._list.item(i)
                if it.flags() & QtCore.Qt.ItemIsEnabled:
                    it.setCheckState(QtCore.Qt.Unchecked)
        finally:
            self._syncing = False
        self._update_label()
        self.selectionChanged.emit("")

    def _filter_items(self, text: str):
        q = text.strip().lower()
        for i in range(self._list.count()):
            it = self._list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def _on_item_changed(self, _item):
        if self._syncing:
            return
        self._update_label()
        self.selectionChanged.emit(self.selected_csv())

    def _update_label(self):
        sel = self.selected_fields()
        if not sel:
            self.setText(self._placeholder)
        elif len(sel) <= 3:
            self.setText(", ".join(sel))
        else:
            self.setText(f"{', '.join(sel[:2])} (+{len(sel) - 2} more)")


class DomainValuePickerWidget(QtWidgets.QWidget):
    """
    Hybrid CSV text input + checkable coded-value Domain Picker button.
    Users can freely type comma-separated values OR click 'Pick...' to check/uncheck
    from domains auto-detected via QGIS ValueMap / FileGDB / GeoPackage / Schema Template.
    """

    valueChanged = QtCore.pyqtSignal(str)

    def __init__(self, initial_csv: str = "", placeholder: str = "", parent=None):
        super().__init__(parent)
        self._domain_values: List[str] = []
        self._domain_labels: Dict[str, str] = {}
        self._last_auto_csv: Optional[str] = None
        self._syncing = False

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.edit = QtWidgets.QLineEdit(initial_csv)
        if placeholder:
            self.edit.setPlaceholderText(placeholder)
        self.edit.textChanged.connect(self._on_edit_changed)
        lay.addWidget(self.edit, 1)

        self.pick_btn = QtWidgets.QToolButton()
        self.pick_btn.setText("Pick...")
        self.pick_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.pick_btn.setEnabled(False)
        self.pick_btn.setToolTip("No coded-value domain detected for the selected field")
        lay.addWidget(self.pick_btn)

        self._menu = QtWidgets.QMenu(self)
        self._menu.aboutToShow.connect(self._rebuild_menu)
        self.pick_btn.setMenu(self._menu)

    def set_domain(self, values: List[str], labels: Optional[Dict[str, str]] = None, auto_fill: bool = True):
        """Update available coded-value domain choices for the currently selected attribute field."""
        self._domain_values = list(values or [])
        self._domain_labels = dict(labels or {})
        if self._domain_values:
            self.pick_btn.setEnabled(True)
            self.pick_btn.setText(f"Pick ({len(self._domain_values)})")
            preview = ", ".join(
                f"{v}={self._domain_labels[v]}" if v in self._domain_labels and self._domain_labels[v] != v else v
                for v in self._domain_values[:6]
            )
            if len(self._domain_values) > 6:
                preview += ", ..."
            self.pick_btn.setToolTip(f"Pick from detected domain values: {preview}")
            cur = self.edit.text().strip()
            auto_csv = ", ".join(self._domain_values)
            if auto_fill and (not cur or cur == self._last_auto_csv):
                self._last_auto_csv = auto_csv
                self.edit.setText(auto_csv)
        else:
            self.pick_btn.setEnabled(False)
            self.pick_btn.setText("Pick...")
            self.pick_btn.setToolTip("No coded-value domain detected for the selected field")

    def _on_edit_changed(self, txt: str):
        if not self._syncing:
            self.valueChanged.emit(txt.strip())

    def _rebuild_menu(self):
        self._menu.clear()
        if not self._domain_values:
            return
        cur_tokens = {v.strip() for v in self.edit.text().split(",") if v.strip()}

        container = QtWidgets.QWidget(self._menu)
        c_lay = QtWidgets.QVBoxLayout(container)
        c_lay.setContentsMargins(6, 6, 6, 6)
        c_lay.setSpacing(4)

        btn_bar = QtWidgets.QHBoxLayout()
        btn_bar.setSpacing(4)
        b_all = QtWidgets.QPushButton("All")
        b_all.setFixedHeight(22)
        b_clr = QtWidgets.QPushButton("Clear")
        b_clr.setFixedHeight(22)
        btn_bar.addWidget(b_all)
        btn_bar.addWidget(b_clr)
        btn_bar.addStretch()
        c_lay.addLayout(btn_bar)

        lw = QtWidgets.QListWidget()
        lw.setMinimumWidth(220)
        lw.setMaximumHeight(200)
        for v in self._domain_values:
            desc = self._domain_labels.get(v, "")
            label = f"{v} — {desc}" if (desc and desc != v) else v
            item = QtWidgets.QListWidgetItem(label)
            item.setData(QtCore.Qt.UserRole, v)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if v in cur_tokens else QtCore.Qt.Unchecked)
            lw.addItem(item)
        c_lay.addWidget(lw)

        def _sync_from_list():
            picked = [
                str(lw.item(i).data(QtCore.Qt.UserRole))
                for i in range(lw.count())
                if lw.item(i).checkState() == QtCore.Qt.Checked
            ]
            new_csv = ", ".join(picked)
            self._last_auto_csv = new_csv
            self.edit.setText(new_csv)

        lw.itemChanged.connect(lambda _it: _sync_from_list())
        b_all.clicked.connect(
            lambda: (
                lw.blockSignals(True),
                [lw.item(i).setCheckState(QtCore.Qt.Checked) for i in range(lw.count())],
                lw.blockSignals(False),
                _sync_from_list(),
            )
        )
        b_clr.clicked.connect(
            lambda: (
                lw.blockSignals(True),
                [lw.item(i).setCheckState(QtCore.Qt.Unchecked) for i in range(lw.count())],
                lw.blockSignals(False),
                _sync_from_list(),
            )
        )

        wa = QtWidgets.QWidgetAction(self._menu)
        wa.setDefaultWidget(container)
        self._menu.addAction(wa)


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
    Enhanced Topology Rule Builder:
    - Live vector illustration + description for every topology rule.
    - Multi-select Rules AND multi-select Target Layers (A).
    - Bidirectional cascading filter:
        * Selecting Rules filters compatible Target Layers (union of geometry types).
        * Selecting Target Layers filters compatible Rules (union of geometry types).
    - Automatically pairs each checked Rule only with geometry-compatible checked Target Layers.
    """

    def __init__(self, layers_metadata: Dict[str, Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Topology Rule(s)")
        self.resize(860, 720)
        self.setMinimumSize(740, 620)

        # Keep only spatial layers (exclude non-spatial TABLE)
        self.layers_metadata: Dict[str, Dict[str, Any]] = {
            name: info
            for name, info in sorted(layers_metadata.items())
            if str(info.get("category", "UNKNOWN")).upper() != "TABLE"
        }
        self.rule_metas: List[RuleMetadata] = sorted(
            RuleRegistry.all_metadata(),
            key=lambda m: (m.category, m.display_name),
        )

        # Anchor tracks which side initiated cascading filtering ("rules", "targets", or None)
        self._filter_anchor: Optional[str] = None
        self._syncing = False
        # Per-rule advanced parameters configured by user: {rule_code: {param_key: value}}
        self._rule_params: Dict[str, Dict[str, Any]] = {}

        self._init_ui()

    # ==========================================================================
    # UI Setup
    # ==========================================================================

    def _init_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        pal = get_theme_palette(self)

        # --- Top: Rule Illustration & Description Card (fixed height so layout never jumps) ---
        preview_card = QtWidgets.QFrame()
        preview_card.setObjectName("previewCard")
        preview_card.setFixedHeight(176)
        preview_card.setStyleSheet(
            f"QFrame#previewCard {{ background-color: {pal['preview_bg']}; "
            f"border: 1px solid {pal['preview_border']}; border-radius: 7px; }}"
        )
        p_lay = QtWidgets.QHBoxLayout(preview_card)
        p_lay.setContentsMargins(10, 10, 12, 10)
        p_lay.setSpacing(12)

        self.illustration = RuleIllustrationWidget(self)
        p_lay.addWidget(self.illustration, 0, QtCore.Qt.AlignVCenter)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(4)

        self.rule_title_lbl = QtWidgets.QLabel()
        self.rule_title_lbl.setWordWrap(True)
        self.rule_title_lbl.setStyleSheet(f"font-size: 10.5pt; font-weight: bold; color: {pal['preview_title']};")
        info_col.addWidget(self.rule_title_lbl)

        self.rule_badge_lbl = QtWidgets.QLabel()
        self.rule_badge_lbl.setWordWrap(True)
        self.rule_badge_lbl.setStyleSheet(f"font-size: 8pt; font-weight: bold; color: {pal['preview_badge']};")
        info_col.addWidget(self.rule_badge_lbl)

        self.hint_lbl = QtWidgets.QLabel()
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
        self.hint_lbl.setStyleSheet(f"font-size: 8.8pt; color: {pal['preview_hint']};")
        info_col.addWidget(self.hint_lbl, 1)

        tip_lbl = QtWidgets.QLabel(
            "Tip: Click any rule to preview its illustration. Check multiple rules and/or target layers — "
            "bidirectional geometry filtering automatically pairs only compatible matches."
        )
        tip_lbl.setWordWrap(True)
        tip_lbl.setStyleSheet(f"font-size: 7.8pt; color: {pal['preview_tip']}; font-style: italic;")
        info_col.addWidget(tip_lbl)

        p_lay.addLayout(info_col, 1)
        layout.addWidget(preview_card)

        # --- Middle: Dual Checkable Lists (Rules <-> Target Layers) ---
        lists_splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        lists_splitter.setChildrenCollapsible(False)
        lists_splitter.setMinimumHeight(210)

        # Left Pane: Topology Rules
        rules_box = QtWidgets.QGroupBox("1. Topology Rules (Multi-Select)")
        rules_lay = QtWidgets.QVBoxLayout(rules_box)
        rules_lay.setContentsMargins(8, 8, 8, 8)
        rules_lay.setSpacing(6)

        r_ctrl = QtWidgets.QHBoxLayout()
        r_ctrl.setSpacing(4)
        self.rule_search = QtWidgets.QLineEdit()
        self.rule_search.setPlaceholderText("Search rules...")
        self.rule_search.textChanged.connect(self._apply_search_filters)
        r_ctrl.addWidget(self.rule_search, 1)

        self.btn_rules_all = QtWidgets.QPushButton("All")
        self.btn_rules_all.setToolTip("Check all visible compatible rules")
        self.btn_rules_all.setFixedWidth(44)
        self.btn_rules_all.clicked.connect(self._check_all_compatible_rules)
        r_ctrl.addWidget(self.btn_rules_all)

        self.btn_rules_clear = QtWidgets.QPushButton("Clear")
        self.btn_rules_clear.setToolTip("Uncheck all rules")
        self.btn_rules_clear.setFixedWidth(50)
        self.btn_rules_clear.clicked.connect(self._clear_checked_rules)
        r_ctrl.addWidget(self.btn_rules_clear)
        rules_lay.addLayout(r_ctrl)

        self.rule_list = QtWidgets.QListWidget()
        self.rule_list.setAlternatingRowColors(True)
        self.rule_list.currentItemChanged.connect(self._on_rule_highlighted)
        self.rule_list.itemChanged.connect(self._on_rule_check_changed)
        rules_lay.addWidget(self.rule_list, 1)

        lists_splitter.addWidget(rules_box)

        # Right Pane: Target Layers (A)
        targets_box = QtWidgets.QGroupBox("2. Target Layers (A) (Multi-Select)")
        targets_lay = QtWidgets.QVBoxLayout(targets_box)
        targets_lay.setContentsMargins(8, 8, 8, 8)
        targets_lay.setSpacing(6)

        t_ctrl = QtWidgets.QHBoxLayout()
        t_ctrl.setSpacing(4)
        self.target_search = QtWidgets.QLineEdit()
        self.target_search.setPlaceholderText("Search target layers...")
        self.target_search.textChanged.connect(self._apply_search_filters)
        t_ctrl.addWidget(self.target_search, 1)

        self.btn_targets_all = QtWidgets.QPushButton("All")
        self.btn_targets_all.setToolTip("Check all visible compatible target layers")
        self.btn_targets_all.setFixedWidth(44)
        self.btn_targets_all.clicked.connect(self._check_all_compatible_targets)
        t_ctrl.addWidget(self.btn_targets_all)

        self.btn_targets_clear = QtWidgets.QPushButton("Clear")
        self.btn_targets_clear.setToolTip("Uncheck all target layers")
        self.btn_targets_clear.setFixedWidth(50)
        self.btn_targets_clear.clicked.connect(self._clear_checked_targets)
        t_ctrl.addWidget(self.btn_targets_clear)
        targets_lay.addLayout(t_ctrl)

        self.target_list = QtWidgets.QListWidget()
        self.target_list.setAlternatingRowColors(True)
        self.target_list.itemChanged.connect(self._on_target_check_changed)
        targets_lay.addWidget(self.target_list, 1)

        lists_splitter.addWidget(targets_box)
        lists_splitter.setSizes([410, 360])
        layout.addWidget(lists_splitter, 1)

        # --- Bottom: Reference Layer, Tolerance & Severity ---
        opts_frame = QtWidgets.QFrame()
        opts_layout = QtWidgets.QGridLayout(opts_frame)
        opts_layout.setContentsMargins(2, 2, 2, 2)
        opts_layout.setHorizontalSpacing(10)
        opts_layout.setVerticalSpacing(6)

        opts_layout.addWidget(QtWidgets.QLabel("Reference Layer (B):"), 0, 0)
        self.ref_combo = QtWidgets.QComboBox()
        self.ref_combo.currentIndexChanged.connect(self._update_summary)
        opts_layout.addWidget(self.ref_combo, 0, 1, 1, 3)

        opts_layout.addWidget(QtWidgets.QLabel("Tolerance:"), 1, 0)
        tol_box = QtWidgets.QHBoxLayout()
        tol_box.setSpacing(6)
        self.use_default_tol_cb = QtWidgets.QCheckBox("Rule Default")
        self.use_default_tol_cb.setChecked(True)
        self.use_default_tol_cb.setToolTip("Use each rule's recommended default tolerance")
        self.use_default_tol_cb.toggled.connect(self._on_default_tol_toggled)
        tol_box.addWidget(self.use_default_tol_cb)

        self.tol_spin = QtWidgets.QDoubleSpinBox()
        self.tol_spin.setRange(0.0, 1000.0)
        self.tol_spin.setDecimals(4)
        self.tol_spin.setSingleStep(0.001)
        self.tol_spin.setValue(0.0010)
        self.tol_spin.setSuffix(" m")
        self.tol_spin.setEnabled(False)
        tol_box.addWidget(self.tol_spin, 1)
        opts_layout.addLayout(tol_box, 1, 1)

        opts_layout.addWidget(QtWidgets.QLabel("Severity:"), 1, 2)
        self.severity_combo = QtWidgets.QComboBox()
        self.severity_combo.addItems(["Rule Default", "CRITICAL", "WARNING", "INFO"])
        opts_layout.addWidget(self.severity_combo, 1, 3)

        opts_layout.setColumnStretch(1, 1)
        opts_layout.setColumnStretch(3, 1)
        layout.addWidget(opts_frame)

        # --- Dynamic Advanced Parameters Box (fixed height & always visible so layout never jumps) ---
        self.params_group = QtWidgets.QGroupBox("Advanced Parameters")
        self.params_group.setFixedHeight(132)
        params_outer = QtWidgets.QVBoxLayout(self.params_group)
        params_outer.setContentsMargins(6, 4, 6, 4)
        params_outer.setSpacing(0)

        self._params_scroll = QtWidgets.QScrollArea()
        self._params_scroll.setWidgetResizable(True)
        self._params_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._params_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._params_scroll.viewport().setAutoFillBackground(False)

        self._params_inner = QtWidgets.QWidget()
        self._params_inner.setAutoFillBackground(False)
        self.params_layout = QtWidgets.QGridLayout(self._params_inner)
        self.params_layout.setContentsMargins(4, 4, 4, 4)
        self.params_layout.setHorizontalSpacing(12)
        self.params_layout.setVerticalSpacing(6)
        self.params_layout.setAlignment(QtCore.Qt.AlignTop)

        self._params_scroll.setWidget(self._params_inner)
        params_outer.addWidget(self._params_scroll)
        layout.addWidget(self.params_group)

        # Warning / Summary banner
        self.summary_lbl = QtWidgets.QLabel()
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet(
            f"background-color: {pal['summary_neutral_bg']}; color: {pal['summary_neutral_fg']}; "
            f"border: 1px solid {pal['summary_neutral_border']}; "
            "border-radius: 5px; padding: 6px 10px; font-size: 8.5pt; font-weight: bold;"
        )
        layout.addWidget(self.summary_lbl)

        # Action Buttons
        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QtWidgets.QPushButton("Add Rule(s)")
        self.ok_btn.setDefault(True)
        self.ok_btn.setStyleSheet(
            "QPushButton { background-color: #0284C7; color: white; font-weight: bold; "
            "border: none; border-radius: 4px; padding: 6px 14px; }"
            "QPushButton:hover { background-color: #0369A1; }"
            f"QPushButton:disabled {{ background-color: {pal['btn_disabled_bg']}; color: {pal['btn_disabled_fg']}; }}"
        )
        self.ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.ok_btn)
        layout.addLayout(btn_row)

        # Populate lists
        self._populate_lists()
        if self.rule_list.count() > 0:
            self.rule_list.setCurrentRow(0)
        self._apply_cascading_filter()

    # ==========================================================================
    # List Population & Preview
    # ==========================================================================

    def _populate_lists(self):
        self._syncing = True
        try:
            self.rule_list.clear()
            for meta in self.rule_metas:
                item = QtWidgets.QListWidgetItem(meta.display_name)
                item.setData(QtCore.Qt.UserRole, meta)
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(QtCore.Qt.Unchecked)
                item.setToolTip(meta.description or meta.display_name)
                self.rule_list.addItem(item)

            self.target_list.clear()
            for name, info in self.layers_metadata.items():
                geom = info.get("geom_type", "Unknown")
                cat = str(info.get("category", "UNKNOWN")).upper()
                item = QtWidgets.QListWidgetItem(f"{name}  [{geom}]")
                item.setData(QtCore.Qt.UserRole, (name, cat, geom))
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(QtCore.Qt.Unchecked)
                item.setToolTip(f"Layer: {name} | Geometry: {geom} ({cat})")
                self.target_list.addItem(item)
        finally:
            self._syncing = False

    def _on_rule_highlighted(
        self,
        current: Optional[QtWidgets.QListWidgetItem],
        _previous: Optional[QtWidgets.QListWidgetItem],
    ):
        if current is None:
            return
        meta: Optional[RuleMetadata] = current.data(QtCore.Qt.UserRole)
        if meta is None:
            return

        self.illustration.set_rule(meta.code, meta.category)
        self.rule_title_lbl.setText(meta.display_name)

        target_txt = ", ".join(c for c in meta.target_categories if c != "UNKNOWN") or "ANY"
        if meta.ref_categories:
            ref_txt = f"Reference (B): {', '.join(meta.ref_categories)}"
        else:
            ref_txt = "Intra-Layer"
        self.rule_badge_lbl.setText(
            f"Target (A): {target_txt}   |   {ref_txt}   |   Default Tol: {meta.default_tolerance:.4f} m   |   {meta.default_severity}"
        )
        self.hint_lbl.setText(meta.description or meta.display_name)

        if self.use_default_tol_cb.isChecked() and len(self._checked_rules()) <= 1:
            self.tol_spin.setValue(meta.default_tolerance)

        self._rebuild_params_ui(meta)

    def _available_fields_for_rule(self, meta: RuleMetadata) -> List[str]:
        """
        Return attribute field names gathered during Tab 1 Data Audit for target layers
        compatible with `meta`. Common fields shared across all checked layers come first.
        """
        checked_targets = [
            name for name, cat, _ in self._checked_targets()
            if self._is_pair_compatible(meta, cat)
        ]
        target_names = checked_targets or [
            name for name, info in self.layers_metadata.items()
            if self._is_pair_compatible(meta, str(info.get("category", "UNKNOWN")).upper())
        ]

        field_sets: List[List[str]] = []
        for name in target_names:
            flds = self.layers_metadata.get(name, {}).get("fields") or []
            if flds:
                field_sets.append(list(flds))

        if not field_sets:
            return []

        # Fields present in all selected layers first, then remaining fields alphabetically
        common = set(field_sets[0])
        for fs in field_sets[1:]:
            common &= set(fs)
        all_fields: Set[str] = set()
        for fs in field_sets:
            all_fields.update(fs)

        common_sorted = sorted(common, key=str.lower)
        others_sorted = sorted(all_fields - common, key=str.lower)
        return common_sorted + others_sorted

    def _rebuild_params_ui(self, meta: RuleMetadata):
        """Dynamically render rule-specific Advanced Parameters."""
        while self.params_layout.count():
            item = self.params_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        specs = getattr(meta, "param_specs", ())
        self.params_group.setTitle(f"Advanced Parameters — {meta.display_name}")
        if not specs:
            pal = get_theme_palette(self)
            empty_lbl = QtWidgets.QLabel("No additional advanced parameters for this rule.")
            empty_lbl.setStyleSheet(f"color: {pal['subtle_text']}; font-style: italic; font-size: 8.5pt;")
            self.params_layout.addWidget(empty_lbl, 0, 0, 1, 4)
            return

        stored = self._rule_params.get(meta.code, {})
        avail_fields = self._available_fields_for_rule(meta)
        avail_domains = self._available_domains_for_rule(meta)
        domain_pickers: List[DomainValuePickerWidget] = []
        field_combos: List[QtWidgets.QComboBox] = []

        for idx, spec in enumerate(specs):
            row = idx // 2
            col_base = (idx % 2) * 2
            current_val = stored.get(spec.key, spec.default)

            if spec.param_type == "bool":
                cb = QtWidgets.QCheckBox(spec.label)
                cb.setChecked(bool(current_val))
                cb.setToolTip(spec.tooltip)
                cb.toggled.connect(
                    lambda checked, code=meta.code, s=spec: self._set_rule_param(code, s, bool(checked))
                )
                self.params_layout.addWidget(cb, row, col_base, 1, 2)
            elif spec.param_type == "float":
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                spin = QtWidgets.QDoubleSpinBox()
                spin.setRange(spec.min_val, spec.max_val)
                spin.setDecimals(spec.decimals)
                spin.setSingleStep(spec.step)
                if spec.unit:
                    spin.setSuffix(f" {spec.unit}")
                spin.setValue(float(current_val))
                spin.setToolTip(spec.tooltip)
                spin.valueChanged.connect(
                    lambda val, code=meta.code, s=spec: self._set_rule_param(code, s, float(val))
                )
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(spin, row, col_base + 1)
            elif spec.param_type == "field_multi":
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                ms_btn = MultiSelectFieldButton(
                    available_fields=avail_fields,
                    selected_csv=str(current_val),
                    placeholder=spec.placeholder or "Select attribute field(s)...",
                    parent=self.params_group,
                )
                ms_btn.setToolTip(spec.tooltip)
                ms_btn.selectionChanged.connect(
                    lambda csv_txt, code=meta.code, s=spec: self._set_rule_param(code, s, csv_txt)
                )
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(ms_btn, row, col_base + 1)
            elif spec.param_type == "field_single":
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                combo = QtWidgets.QComboBox()
                combo.setEditable(True)
                combo.addItem("(None)", "")
                for fn in avail_fields:
                    combo.addItem(fn, fn)
                cur_str = str(current_val).strip()
                if cur_str:
                    cidx = combo.findText(cur_str, QtCore.Qt.MatchFixedString)
                    if cidx >= 0:
                        combo.setCurrentIndex(cidx)
                    else:
                        combo.setCurrentText(cur_str)
                combo.setToolTip(spec.tooltip)
                combo.currentTextChanged.connect(
                    lambda txt, code=meta.code, s=spec: self._set_rule_param(
                        code, s, "" if txt.strip() == "(None)" else txt.strip()
                    )
                )
                field_combos.append(combo)
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(combo, row, col_base + 1)
            elif spec.param_type == "domain_csv":
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                picker = DomainValuePickerWidget(
                    initial_csv=str(current_val),
                    placeholder=spec.placeholder,
                    parent=self._params_inner,
                )
                picker.edit.setToolTip(spec.tooltip)
                picker.valueChanged.connect(
                    lambda txt, code=meta.code, s=spec: self._set_rule_param(code, s, txt)
                )
                domain_pickers.append(picker)
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(picker, row, col_base + 1)
            elif spec.param_type == "crs_choice":
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                combo = QtWidgets.QComboBox()
                combo.setEditable(True)
                for crs_code, crs_label in MEASUREMENT_CRS_PRESETS:
                    combo.addItem(crs_label, crs_code)
                cur_str = str(current_val or spec.default).strip()
                cidx = combo.findData(cur_str)
                if cidx >= 0:
                    combo.setCurrentIndex(cidx)
                elif cur_str:
                    combo.setCurrentText(cur_str)
                combo.setToolTip(spec.tooltip)
                combo.currentTextChanged.connect(
                    lambda txt, code=meta.code, s=spec: self._set_rule_param(
                        code, s, txt.split("—")[0].split(" - ")[0].strip() or str(s.default)
                    )
                )
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(combo, row, col_base + 1)
            else:
                lbl = QtWidgets.QLabel(f"{spec.label}:")
                lbl.setToolTip(spec.tooltip)
                edit = QtWidgets.QLineEdit(str(current_val))
                edit.setPlaceholderText(spec.placeholder)
                edit.setToolTip(spec.tooltip)
                edit.textChanged.connect(
                    lambda txt, code=meta.code, s=spec: self._set_rule_param(code, s, txt.strip())
                )
                self.params_layout.addWidget(lbl, row, col_base)
                self.params_layout.addWidget(edit, row, col_base + 1)

        # Wire field_single -> domain_csv auto-population & domain picker refresh
        if field_combos and domain_pickers:
            def _sync_domains_for_field(field_txt: str, auto_fill: bool = True):
                fk = "" if field_txt.strip() == "(None)" else field_txt.strip().lower()
                dinfo = avail_domains.get(fk, {})
                vals = dinfo.get("values", [])
                lbls = dinfo.get("labels", {})
                for pk in domain_pickers:
                    pk.set_domain(vals, lbls, auto_fill=auto_fill)

            for fcb in field_combos:
                fcb.currentTextChanged.connect(lambda txt: _sync_domains_for_field(txt, auto_fill=True))
            _sync_domains_for_field(field_combos[0].currentText(), auto_fill=False)

        self.params_layout.setColumnStretch(1, 1)
        self.params_layout.setColumnStretch(3, 1)
        self.params_group.setVisible(True)

    def _available_domains_for_rule(self, meta: RuleMetadata) -> Dict[str, dict]:
        """Collect detected coded-value domains {field_lower: {values, labels}} for checked/compatible layers."""
        target_names = [
            name for name in self._checked_targets()
            if self.layers_metadata.get(name, {}).get("category") in meta.target_categories
        ]
        if not target_names:
            target_names = [
                name for name, info in self.layers_metadata.items()
                if info.get("category") in meta.target_categories
            ]
        merged: Dict[str, dict] = {}
        for name in target_names:
            doms = self.layers_metadata.get(name, {}).get("domains") or {}
            for fk, dinfo in doms.items():
                if fk not in merged and dinfo.get("values"):
                    merged[fk] = dinfo
        return merged

    def _set_rule_param(self, rule_code: str, spec, value: Any):
        bucket = self._rule_params.setdefault(rule_code, {})
        if value == spec.default or (isinstance(value, str) and not value):
            bucket.pop(spec.key, None)
            if not bucket:
                self._rule_params.pop(rule_code, None)
        else:
            bucket[spec.key] = value

    def _on_default_tol_toggled(self, checked: bool):
        self.tol_spin.setEnabled(not checked)

    # ==========================================================================
    # Bidirectional Cascading Filter (Rules <-> Target Layers)
    # ==========================================================================

    def _checked_rules(self) -> List[RuleMetadata]:
        res: List[RuleMetadata] = []
        for i in range(self.rule_list.count()):
            it = self.rule_list.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                res.append(it.data(QtCore.Qt.UserRole))
        return res

    def _checked_targets(self) -> List[Tuple[str, str, str]]:
        res: List[Tuple[str, str, str]] = []
        for i in range(self.target_list.count()):
            it = self.target_list.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                res.append(it.data(QtCore.Qt.UserRole))
        return res

    @staticmethod
    def _is_pair_compatible(meta: RuleMetadata, target_cat: str) -> bool:
        return target_cat in meta.target_categories or target_cat == "UNKNOWN"

    def _on_rule_check_changed(self, item: QtWidgets.QListWidgetItem):
        if self._syncing:
            return
        self.rule_list.setCurrentItem(item)
        if self._filter_anchor is None and item.checkState() == QtCore.Qt.Checked:
            self._filter_anchor = "rules"
        self._apply_cascading_filter()

    def _on_target_check_changed(self, item: QtWidgets.QListWidgetItem):
        if self._syncing:
            return
        if self._filter_anchor is None and item.checkState() == QtCore.Qt.Checked:
            self._filter_anchor = "targets"
        self._apply_cascading_filter()

    def _set_item_enabled(self, item: QtWidgets.QListWidgetItem, enabled: bool):
        pal = get_theme_palette(self)
        flags = item.flags()
        if enabled:
            item.setFlags(flags | QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
            item.setForeground(QtGui.QBrush(QtGui.QColor(pal["body_text"])))
        else:
            if item.checkState() == QtCore.Qt.Checked:
                item.setCheckState(QtCore.Qt.Unchecked)
            item.setFlags((flags & ~QtCore.Qt.ItemIsEnabled) | QtCore.Qt.ItemIsUserCheckable)
            item.setForeground(QtGui.QBrush(QtGui.QColor(pal["disabled_text"])))

    def _apply_cascading_filter(self):
        self._syncing = True
        try:
            checked_rules = self._checked_rules()
            checked_targets = self._checked_targets()

            # Reset or switch anchor if the anchor side was completely cleared
            if self._filter_anchor == "rules" and not checked_rules:
                self._filter_anchor = "targets" if checked_targets else None
            elif self._filter_anchor == "targets" and not checked_targets:
                self._filter_anchor = "rules" if checked_rules else None

            if self._filter_anchor == "rules":
                # Keep all rules enabled so user can combine e.g. Line + Point rules freely
                for i in range(self.rule_list.count()):
                    self._set_item_enabled(self.rule_list.item(i), True)

                # Filter Target Layers to union of allowed target geometries
                allowed_cats: Set[str] = set()
                for m in checked_rules:
                    allowed_cats.update(m.target_categories)

                for i in range(self.target_list.count()):
                    it = self.target_list.item(i)
                    _, cat, _ = it.data(QtCore.Qt.UserRole)
                    compatible = (cat in allowed_cats) or (cat == "UNKNOWN")
                    self._set_item_enabled(it, compatible)

            elif self._filter_anchor == "targets":
                # Keep all target layers enabled so user can combine e.g. Line + Point layers freely
                for i in range(self.target_list.count()):
                    self._set_item_enabled(self.target_list.item(i), True)

                # Filter Rules to those compatible with at least one checked target geometry
                selected_cats: Set[str] = {cat for _, cat, _ in checked_targets}
                for i in range(self.rule_list.count()):
                    it = self.rule_list.item(i)
                    meta: RuleMetadata = it.data(QtCore.Qt.UserRole)
                    compatible = any(self._is_pair_compatible(meta, c) for c in selected_cats)
                    self._set_item_enabled(it, compatible)

            else:
                # No selection yet: everything enabled
                for i in range(self.rule_list.count()):
                    self._set_item_enabled(self.rule_list.item(i), True)
                for i in range(self.target_list.count()):
                    self._set_item_enabled(self.target_list.item(i), True)
        finally:
            self._syncing = False

        self._apply_search_filters()
        self._refresh_reference_combo()
        cur_item = self.rule_list.currentItem()
        if cur_item is not None and cur_item.data(QtCore.Qt.UserRole) is not None:
            self._rebuild_params_ui(cur_item.data(QtCore.Qt.UserRole))
        self._update_summary()

    def _apply_search_filters(self):
        rq = self.rule_search.text().strip().lower()
        for i in range(self.rule_list.count()):
            it = self.rule_list.item(i)
            meta: RuleMetadata = it.data(QtCore.Qt.UserRole)
            txt = f"{meta.display_name} {meta.code} {meta.category} {meta.description}".lower()
            it.setHidden(bool(rq) and rq not in txt)

        tq = self.target_search.text().strip().lower()
        for i in range(self.target_list.count()):
            it = self.target_list.item(i)
            it.setHidden(bool(tq) and tq not in it.text().lower())

    def _check_all_compatible_rules(self):
        self._syncing = True
        try:
            if self._filter_anchor is None:
                self._filter_anchor = "rules"
            for i in range(self.rule_list.count()):
                it = self.rule_list.item(i)
                if not it.isHidden() and (it.flags() & QtCore.Qt.ItemIsEnabled):
                    it.setCheckState(QtCore.Qt.Checked)
        finally:
            self._syncing = False
        self._apply_cascading_filter()

    def _clear_checked_rules(self):
        self._syncing = True
        try:
            for i in range(self.rule_list.count()):
                self.rule_list.item(i).setCheckState(QtCore.Qt.Unchecked)
        finally:
            self._syncing = False
        self._apply_cascading_filter()

    def _check_all_compatible_targets(self):
        self._syncing = True
        try:
            if self._filter_anchor is None:
                self._filter_anchor = "targets"
            for i in range(self.target_list.count()):
                it = self.target_list.item(i)
                if not it.isHidden() and (it.flags() & QtCore.Qt.ItemIsEnabled):
                    it.setCheckState(QtCore.Qt.Checked)
        finally:
            self._syncing = False
        self._apply_cascading_filter()

    def _clear_checked_targets(self):
        self._syncing = True
        try:
            for i in range(self.target_list.count()):
                self.target_list.item(i).setCheckState(QtCore.Qt.Unchecked)
        finally:
            self._syncing = False
        self._apply_cascading_filter()

    # ==========================================================================
    # Reference Layer & Auto-Pairing Summary
    # ==========================================================================

    def _refresh_reference_combo(self):
        prev_ref = self.ref_combo.currentData()
        checked_rules = self._checked_rules()
        needed_ref_cats: Set[str] = set()
        for m in checked_rules:
            if m.ref_categories:
                needed_ref_cats.update(m.ref_categories)

        self.ref_combo.blockSignals(True)
        self.ref_combo.clear()
        if needed_ref_cats:
            eligible_b = [
                (name, info)
                for name, info in self.layers_metadata.items()
                if str(info.get("category", "UNKNOWN")).upper() in needed_ref_cats
                or str(info.get("category", "UNKNOWN")).upper() == "UNKNOWN"
            ]
            if eligible_b:
                for name, info in eligible_b:
                    self.ref_combo.addItem(f"{name}  [{info.get('geom_type', '')}]", name)
                self.ref_combo.setEnabled(True)
                idx = self.ref_combo.findData(prev_ref)
                if idx >= 0:
                    self.ref_combo.setCurrentIndex(idx)
            else:
                self.ref_combo.addItem(f"(No compatible reference layer: {', '.join(sorted(needed_ref_cats))})", None)
                self.ref_combo.setEnabled(False)
        else:
            self.ref_combo.addItem("(Not used — Intra-Layer rules only)", None)
            self.ref_combo.setEnabled(False)
        self.ref_combo.blockSignals(False)

    def _compute_compatible_pairs(self) -> List[Tuple[RuleMetadata, str, str, Optional[str]]]:
        """
        Automatically pairs each checked rule with every checked target layer whose
        geometry category matches meta.target_categories (and valid ref layer for inter-layer rules).
        """
        checked_rules = self._checked_rules()
        checked_targets = self._checked_targets()
        ref_layer = self.ref_combo.currentData() if self.ref_combo.isEnabled() else None
        ref_cat = (
            str(self.layers_metadata.get(ref_layer, {}).get("category", "UNKNOWN")).upper()
            if ref_layer
            else None
        )

        pairs: List[Tuple[RuleMetadata, str, str, Optional[str]]] = []
        for meta in checked_rules:
            for target_name, target_cat, target_geom in checked_targets:
                if not self._is_pair_compatible(meta, target_cat):
                    continue
                if meta.ref_categories:
                    if not ref_layer or ref_layer == target_name:
                        continue
                    if ref_cat not in meta.ref_categories and ref_cat != "UNKNOWN":
                        continue
                    pairs.append((meta, target_name, target_geom, ref_layer))
                else:
                    pairs.append((meta, target_name, target_geom, None))
        return pairs

    def _update_summary(self):
        pal = get_theme_palette(self)
        checked_rules = self._checked_rules()
        checked_targets = self._checked_targets()
        pairs = self._compute_compatible_pairs()

        if not checked_rules and not checked_targets:
            self.summary_lbl.setText("Select one or more Topology Rules and Target Layers to build compatible pairs.")
            self.summary_lbl.setStyleSheet(
                f"background-color: {pal['summary_neutral_bg']}; color: {pal['muted_text']}; "
                f"border: 1px solid {pal['summary_neutral_border']}; "
                "border-radius: 5px; padding: 6px 10px; font-size: 8.5pt;"
            )
            self.ok_btn.setText("Add Rule(s)")
            self.ok_btn.setEnabled(False)
            return

        if not pairs:
            if not checked_rules:
                msg = f"{len(checked_targets)} target layer(s) selected — now check one or more compatible rules."
            elif not checked_targets:
                msg = f"{len(checked_rules)} rule(s) selected — now check one or more compatible target layers."
            else:
                msg = "No valid rule-layer pairs (check Reference Layer B or geometry compatibility)."
            self.summary_lbl.setText(msg)
            self.summary_lbl.setStyleSheet(
                f"background-color: {pal['summary_warn_bg']}; color: {pal['summary_warn_fg']}; "
                f"border: 1px solid {pal['summary_warn_border']}; "
                "border-radius: 5px; padding: 6px 10px; font-size: 8.5pt; font-weight: bold;"
            )
            self.ok_btn.setText("Add Rule(s)")
            self.ok_btn.setEnabled(False)
            return

        self.summary_lbl.setText(
            f"Ready: {len(pairs)} compatible rule pair(s) will be added "
            f"({len(checked_rules)} rule(s) × {len(checked_targets)} target layer(s), auto-matched by geometry)."
        )
        self.summary_lbl.setStyleSheet(
            f"background-color: {pal['summary_ok_bg']}; color: {pal['summary_ok_fg']}; "
            f"border: 1px solid {pal['summary_ok_border']}; "
            "border-radius: 5px; padding: 6px 10px; font-size: 8.5pt; font-weight: bold;"
        )
        self.ok_btn.setText(f"Add {len(pairs)} Rule(s)")
        self.ok_btn.setEnabled(True)

    # ==========================================================================
    # Accept & Rule Generation
    # ==========================================================================

    def accept(self):
        if not self._compute_compatible_pairs():
            QtWidgets.QMessageBox.warning(
                self, "Warning", "Please select at least one compatible Topology Rule and Target Layer."
            )
            return
        super().accept()

    def get_rules(self, start_index: int = 1) -> List[TopologyRule]:
        """Return all auto-matched TopologyRule instances."""
        pairs = self._compute_compatible_pairs()
        use_def_tol = self.use_default_tol_cb.isChecked()
        custom_tol = self.tol_spin.value()
        sev_choice = self.severity_combo.currentText()

        rules: List[TopologyRule] = []
        for offset, (meta, target_name, target_geom, ref_layer) in enumerate(pairs):
            tol = meta.default_tolerance if use_def_tol else custom_tol
            sev = meta.default_severity if sev_choice == "Rule Default" else sev_choice
            rule_params = dict(self._rule_params.get(meta.code, {}))
            rules.append(
                TopologyRule(
                    rule_id=f"R_{start_index + offset:03d}",
                    rule_type=meta.code,
                    target_layer=target_name,
                    reference_layer=ref_layer,
                    target_geom_type=target_geom,
                    tolerance=tol,
                    severity=sev,
                    enabled=True,
                    params=rule_params,
                )
            )
        return rules

    def get_rule(self, rule_id: str) -> Optional[TopologyRule]:
        """Backward-compatible single-rule accessor."""
        rules = self.get_rules(start_index=1)
        if not rules:
            return None
        rules[0].rule_id = rule_id
        return rules[0]


class EditRuleDialog(QtWidgets.QDialog):
    """
    In-place editor dialog for an existing TopologyRule.
    Allows modifying Tolerance (m), Severity, Reference Layer (B), and rule-specific
    Advanced Parameters without removing and re-adding the rule.
    """

    def __init__(
        self,
        rule: TopologyRule,
        layers_metadata: Dict[str, Dict[str, Any]],
        parent=None,
    ):
        super().__init__(parent)
        self.rule = rule
        self.layers_metadata = layers_metadata
        self.meta: Optional[RuleMetadata] = next(
            (m for m in RuleRegistry.all_metadata() if m.code == rule.rule_type),
            None,
        )
        self._params: Dict[str, Any] = dict(rule.params or {})

        self.setWindowTitle(f"Edit Topology Rule — {rule.rule_id} ({rule.target_layer})")
        self.resize(620, 420)
        self._init_ui()

    def _init_ui(self):
        pal = get_theme_palette(self)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        # --- Top: Rule Illustration & Header Card ---
        preview_card = QtWidgets.QFrame()
        preview_card.setObjectName("previewCard")
        preview_card.setStyleSheet(
            f"QFrame#previewCard {{ background-color: {pal['preview_bg']}; "
            f"border: 1px solid {pal['preview_border']}; border-radius: 7px; }}"
        )
        p_lay = QtWidgets.QHBoxLayout(preview_card)
        p_lay.setContentsMargins(10, 10, 12, 10)
        p_lay.setSpacing(12)

        self.illustration = RuleIllustrationWidget(self)
        self.illustration.set_rule(
            self.rule.rule_type,
            self.meta.category if self.meta else "",
        )
        p_lay.addWidget(self.illustration)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(4)

        title_txt = self.meta.display_name if self.meta else self.rule.rule_type
        title_lbl = QtWidgets.QLabel(title_txt)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet(f"font-size: 10.5pt; font-weight: bold; color: {pal['preview_title']};")
        info_col.addWidget(title_lbl)

        badge_lbl = QtWidgets.QLabel(
            f"Rule ID: {self.rule.rule_id}   |   Target (A): {self.rule.target_layer}   |   Code: {self.rule.rule_type}"
        )
        badge_lbl.setWordWrap(True)
        badge_lbl.setStyleSheet(f"font-size: 8pt; font-weight: bold; color: {pal['preview_badge']};")
        info_col.addWidget(badge_lbl)

        desc_lbl = QtWidgets.QLabel((self.meta.description if self.meta else "") or title_txt)
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet(f"font-size: 9pt; color: {pal['preview_hint']};")
        info_col.addWidget(desc_lbl, 1)

        p_lay.addLayout(info_col, 1)
        layout.addWidget(preview_card)

        # --- Core Settings: Tolerance, Severity, Reference Layer (B) ---
        core_group = QtWidgets.QGroupBox("Rule Settings")
        core_form = QtWidgets.QGridLayout(core_group)
        core_form.setContentsMargins(10, 8, 10, 8)
        core_form.setHorizontalSpacing(12)
        core_form.setVerticalSpacing(8)

        core_form.addWidget(QtWidgets.QLabel("Tolerance (m):"), 0, 0)
        self.tol_spin = QtWidgets.QDoubleSpinBox()
        self.tol_spin.setRange(0.0, 100000.0)
        self.tol_spin.setDecimals(4)
        self.tol_spin.setSingleStep(0.001)
        self.tol_spin.setValue(float(self.rule.tolerance))
        core_form.addWidget(self.tol_spin, 0, 1)

        core_form.addWidget(QtWidgets.QLabel("Severity:"), 0, 2)
        self.severity_combo = QtWidgets.QComboBox()
        self.severity_combo.addItems(["CRITICAL", "WARNING", "INFO"])
        sidx = self.severity_combo.findText(self.rule.severity or "WARNING")
        if sidx >= 0:
            self.severity_combo.setCurrentIndex(sidx)
        core_form.addWidget(self.severity_combo, 0, 3)

        self.ref_combo: Optional[QtWidgets.QComboBox] = None
        if self.meta and self.meta.ref_categories:
            core_form.addWidget(QtWidgets.QLabel("Reference Layer (B):"), 1, 0)
            self.ref_combo = QtWidgets.QComboBox()
            ref_cats = set(self.meta.ref_categories or ())
            for name, info in sorted(self.layers_metadata.items(), key=lambda kv: kv[0].lower()):
                cat = str(info.get("category", "UNKNOWN")).upper()
                if not ref_cats or cat in ref_cats:
                    gtype = info.get("geom_type", "")
                    self.ref_combo.addItem(f"{name} ({gtype})" if gtype else name, name)
            if self.rule.reference_layer:
                ridx = self.ref_combo.findData(self.rule.reference_layer)
                if ridx >= 0:
                    self.ref_combo.setCurrentIndex(ridx)
                else:
                    self.ref_combo.addItem(self.rule.reference_layer, self.rule.reference_layer)
                    self.ref_combo.setCurrentIndex(self.ref_combo.count() - 1)
            core_form.addWidget(self.ref_combo, 1, 1, 1, 3)

        layout.addWidget(core_group)

        # --- Dynamic Advanced Parameters ---
        specs = getattr(self.meta, "param_specs", ()) if self.meta else ()
        if specs:
            params_group = QtWidgets.QGroupBox(f"Advanced Parameters — {title_txt}")
            params_lay = QtWidgets.QGridLayout(params_group)
            params_lay.setContentsMargins(10, 8, 10, 8)
            params_lay.setHorizontalSpacing(10)
            params_lay.setVerticalSpacing(6)

            avail_fields = list(self.layers_metadata.get(self.rule.target_layer, {}).get("fields") or [])
            avail_fields.sort(key=str.lower)
            avail_domains = dict(self.layers_metadata.get(self.rule.target_layer, {}).get("domains") or {})
            edit_field_combos: List[QtWidgets.QComboBox] = []
            edit_domain_pickers: List[DomainValuePickerWidget] = []

            for idx, spec in enumerate(specs):
                row = idx // 2
                col_base = (idx % 2) * 2
                current_val = self._params.get(spec.key, spec.default)

                if spec.param_type == "bool":
                    cb = QtWidgets.QCheckBox(spec.label)
                    cb.setChecked(bool(current_val))
                    cb.setToolTip(spec.tooltip)
                    cb.toggled.connect(lambda checked, s=spec: self._set_param(s, bool(checked)))
                    params_lay.addWidget(cb, row, col_base, 1, 2)
                elif spec.param_type == "float":
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    spin = QtWidgets.QDoubleSpinBox()
                    spin.setRange(spec.min_val, spec.max_val)
                    spin.setDecimals(spec.decimals)
                    spin.setSingleStep(spec.step)
                    if spec.unit:
                        spin.setSuffix(f" {spec.unit}")
                    spin.setValue(float(current_val))
                    spin.setToolTip(spec.tooltip)
                    spin.valueChanged.connect(lambda val, s=spec: self._set_param(s, float(val)))
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(spin, row, col_base + 1)
                elif spec.param_type == "field_multi":
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    ms_btn = MultiSelectFieldButton(
                        available_fields=avail_fields,
                        selected_csv=str(current_val),
                        placeholder=spec.placeholder or "Select attribute field(s)...",
                        parent=params_group,
                    )
                    ms_btn.setToolTip(spec.tooltip)
                    ms_btn.selectionChanged.connect(lambda csv_txt, s=spec: self._set_param(s, csv_txt))
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(ms_btn, row, col_base + 1)
                elif spec.param_type == "field_single":
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    combo = QtWidgets.QComboBox()
                    combo.setEditable(True)
                    combo.addItem("(None)", "")
                    for fn in avail_fields:
                        combo.addItem(fn, fn)
                    cur_str = str(current_val).strip()
                    if cur_str:
                        cidx = combo.findText(cur_str, QtCore.Qt.MatchFixedString)
                        if cidx >= 0:
                            combo.setCurrentIndex(cidx)
                        else:
                            combo.setCurrentText(cur_str)
                    combo.setToolTip(spec.tooltip)
                    combo.currentTextChanged.connect(
                        lambda txt, s=spec: self._set_param(s, "" if txt.strip() == "(None)" else txt.strip())
                    )
                    edit_field_combos.append(combo)
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(combo, row, col_base + 1)
                elif spec.param_type == "domain_csv":
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    picker = DomainValuePickerWidget(
                        initial_csv=str(current_val),
                        placeholder=spec.placeholder,
                        parent=params_group,
                    )
                    picker.edit.setToolTip(spec.tooltip)
                    picker.valueChanged.connect(lambda txt, s=spec: self._set_param(s, txt))
                    edit_domain_pickers.append(picker)
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(picker, row, col_base + 1)
                elif spec.param_type == "crs_choice":
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    combo = QtWidgets.QComboBox()
                    combo.setEditable(True)
                    for crs_code, crs_label in MEASUREMENT_CRS_PRESETS:
                        combo.addItem(crs_label, crs_code)
                    cur_str = str(current_val or spec.default).strip()
                    cidx = combo.findData(cur_str)
                    if cidx >= 0:
                        combo.setCurrentIndex(cidx)
                    elif cur_str:
                        combo.setCurrentText(cur_str)
                    combo.setToolTip(spec.tooltip)
                    combo.currentTextChanged.connect(
                        lambda txt, s=spec: self._set_param(
                            s, txt.split("—")[0].split(" - ")[0].strip() or str(s.default)
                        )
                    )
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(combo, row, col_base + 1)
                else:
                    lbl = QtWidgets.QLabel(f"{spec.label}:")
                    lbl.setToolTip(spec.tooltip)
                    edit = QtWidgets.QLineEdit(str(current_val))
                    if spec.placeholder:
                        edit.setPlaceholderText(spec.placeholder)
                    edit.setToolTip(spec.tooltip)
                    edit.textChanged.connect(lambda txt, s=spec: self._set_param(s, txt.strip()))
                    params_lay.addWidget(lbl, row, col_base)
                    params_lay.addWidget(edit, row, col_base + 1)

            if edit_field_combos and edit_domain_pickers:
                def _sync_edit_domains(field_txt: str, auto_fill: bool = True):
                    fk = "" if field_txt.strip() == "(None)" else field_txt.strip().lower()
                    dinfo = avail_domains.get(fk, {})
                    vals = dinfo.get("values", [])
                    lbls = dinfo.get("labels", {})
                    for pk in edit_domain_pickers:
                        pk.set_domain(vals, lbls, auto_fill=auto_fill)

                for fcb in edit_field_combos:
                    fcb.currentTextChanged.connect(lambda txt: _sync_edit_domains(txt, auto_fill=True))
                _sync_edit_domains(edit_field_combos[0].currentText(), auto_fill=False)

            layout.addWidget(params_group)

        layout.addStretch(1)

        # --- Action Buttons ---
        btn_row = QtWidgets.QHBoxLayout()
        reset_btn = QtWidgets.QPushButton("Reset Defaults")
        reset_btn.setToolTip("Reset tolerance, severity, and parameters to rule defaults")
        reset_btn.clicked.connect(self._reset_defaults)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch()

        cancel_btn = QtWidgets.QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("Save Changes")
        save_btn.setDefault(True)
        save_btn.setStyleSheet(
            "QPushButton { background-color: #0284C7; color: white; font-weight: bold; "
            "border: none; border-radius: 4px; padding: 6px 14px; }"
            "QPushButton:hover { background-color: #0369A1; }"
        )
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _set_param(self, spec, value: Any):
        if value == spec.default or (isinstance(value, str) and value == "" and spec.default == ""):
            self._params.pop(spec.key, None)
        else:
            self._params[spec.key] = value

    def _reset_defaults(self):
        if self.meta:
            self.tol_spin.setValue(float(self.meta.default_tolerance))
            sidx = self.severity_combo.findText(self.meta.default_severity)
            if sidx >= 0:
                self.severity_combo.setCurrentIndex(sidx)
        self._params.clear()
        self.accept()

    def apply_to_rule(self) -> TopologyRule:
        """Apply edited settings directly onto the existing TopologyRule instance."""
        self.rule.tolerance = float(self.tol_spin.value())
        self.rule.severity = self.severity_combo.currentText()
        if self.ref_combo is not None:
            self.rule.reference_layer = self.ref_combo.currentData() or None
        self.rule.params = dict(self._params)
        return self.rule
