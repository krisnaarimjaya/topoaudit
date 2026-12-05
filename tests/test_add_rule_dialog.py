"""
tests/test_add_rule_dialog.py
Headless PyQt5/PyQGIS verification for AddRuleDialog:
- Vector illustrations render for all registered topology rules
- Bidirectional cascading geometry filter (Rules -> Targets and Targets -> Rules)
- Multi-select auto-pairing (only geometry-compatible rule-layer pairs generated)
"""

import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from qgis.PyQt import QtCore, QtWidgets


def main():
    app = QtWidgets.QApplication([])
    from topoaudit.ui.dialogs import AddRuleDialog

    meta = {
        "PERAIRAN_LN": {"geom_type": "MultiLineString", "category": "LINE"},
        "JALAN_LN": {"geom_type": "MultiLineString", "category": "LINE"},
        "PENUTUP_LAHAN_AR": {"geom_type": "MultiPolygon", "category": "POLYGON"},
        "TOPONIM_PT": {"geom_type": "Point", "category": "POINT"},
    }
    dlg = AddRuleDialog(meta)

    # 1. Verify all registered rule illustrations render cleanly
    assert dlg.rule_list.count() >= 15
    for i in range(dlg.rule_list.count()):
        dlg.rule_list.setCurrentRow(i)
        pm = dlg.illustration.grab()
        assert not pm.isNull() and pm.width() == 200
    print(f"[PASS] 1. Rendered {dlg.rule_list.count()} vector rule illustrations.")

    def find_rule(code):
        for i in range(dlg.rule_list.count()):
            it = dlg.rule_list.item(i)
            if it.data(QtCore.Qt.UserRole).code == code:
                return it
        raise KeyError(code)

    def find_target(name):
        for i in range(dlg.target_list.count()):
            it = dlg.target_list.item(i)
            if it.data(QtCore.Qt.UserRole)[0] == name:
                return it
        raise KeyError(name)

    # 2. Rule -> Target cascading (Line -> only Line targets; Line+Point -> Line+Point targets)
    find_rule("MUST_NOT_HAVE_DANGLES").setCheckState(QtCore.Qt.Checked)
    assert bool(find_target("PERAIRAN_LN").flags() & QtCore.Qt.ItemIsEnabled)
    assert bool(find_target("JALAN_LN").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_target("PENUTUP_LAHAN_AR").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_target("TOPONIM_PT").flags() & QtCore.Qt.ItemIsEnabled)

    find_rule("POINT_DUPLICATES").setCheckState(QtCore.Qt.Checked)
    assert bool(find_target("PERAIRAN_LN").flags() & QtCore.Qt.ItemIsEnabled)
    assert bool(find_target("TOPONIM_PT").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_target("PENUTUP_LAHAN_AR").flags() & QtCore.Qt.ItemIsEnabled)

    find_target("PERAIRAN_LN").setCheckState(QtCore.Qt.Checked)
    find_target("JALAN_LN").setCheckState(QtCore.Qt.Checked)
    find_target("TOPONIM_PT").setCheckState(QtCore.Qt.Checked)
    rules = dlg.get_rules()
    pairs = {(r.rule_type, r.target_layer) for r in rules}
    assert pairs == {
        ("MUST_NOT_HAVE_DANGLES", "PERAIRAN_LN"),
        ("MUST_NOT_HAVE_DANGLES", "JALAN_LN"),
        ("POINT_DUPLICATES", "TOPONIM_PT"),
    }, f"Unexpected pairs: {pairs}"
    print(f"[PASS] 2. Rule -> Target cascading & auto-pairing verified ({len(pairs)} pairs).")

    # 3. Unchecking Point rule automatically disables & unchecks Point target
    find_rule("POINT_DUPLICATES").setCheckState(QtCore.Qt.Unchecked)
    assert not bool(find_target("TOPONIM_PT").flags() & QtCore.Qt.ItemIsEnabled)
    assert find_target("TOPONIM_PT").checkState() == QtCore.Qt.Unchecked
    print("[PASS] 3. Dynamic uncheck cleanup on target list verified.")

    # 4. Reverse: Target -> Rule cascading (Polygon -> Polygon+General; Polygon+Line -> Polygon+Line+General)
    dlg._clear_checked_rules()
    dlg._clear_checked_targets()
    find_target("PENUTUP_LAHAN_AR").setCheckState(QtCore.Qt.Checked)
    assert bool(find_rule("MUST_NOT_OVERLAP").flags() & QtCore.Qt.ItemIsEnabled)
    assert bool(find_rule("OGC_VALIDITY").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_rule("MUST_NOT_HAVE_DANGLES").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_rule("POINT_DUPLICATES").flags() & QtCore.Qt.ItemIsEnabled)

    find_target("PERAIRAN_LN").setCheckState(QtCore.Qt.Checked)
    assert bool(find_rule("MUST_NOT_HAVE_DANGLES").flags() & QtCore.Qt.ItemIsEnabled)
    assert not bool(find_rule("POINT_DUPLICATES").flags() & QtCore.Qt.ItemIsEnabled)

    find_rule("MUST_NOT_OVERLAP").setCheckState(QtCore.Qt.Checked)
    find_rule("MUST_NOT_HAVE_DANGLES").setCheckState(QtCore.Qt.Checked)
    rules2 = dlg.get_rules()
    pairs2 = {(r.rule_type, r.target_layer) for r in rules2}
    assert pairs2 == {
        ("MUST_NOT_OVERLAP", "PENUTUP_LAHAN_AR"),
        ("MUST_NOT_HAVE_DANGLES", "PERAIRAN_LN"),
    }, f"Unexpected reverse pairs: {pairs2}"
    print(f"[PASS] 4. Target -> Rule reverse cascading & auto-pairing verified ({len(pairs2)} pairs).")

    print("\nALL ADD RULE DIALOG TESTS PASSED!")
    app.quit()


if __name__ == "__main__":
    main()
