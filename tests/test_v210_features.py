"""
tests/test_v210_features.py
Automated PyQGIS verification for TopoAudit v2.1.0:
1. MIN_LINE_LENGTH + fix_delete_short_line
2. MIN_POLYGON_AREA + fix_merge_into_neighbor & fix_delete_small_polygon
3. MIN_VERTEX_ANGLE (Line & Polygon) + fix_remove_spike_vertex
4. MIN_FEATURE_SPACING (parallel lines & same_attribute_field)
5. Vector illustrations for all 19 registered rules
6. Incremental / Merge QC results + per-rule Result column + Clear Errors in TopoAuditDockWidget
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsVectorLayer,
)


def _make_layer(geom_uri: str, name: str, fields_spec, rows):
    lyr = QgsVectorLayer(geom_uri, name, "memory")
    prov = lyr.dataProvider()
    if fields_spec:
        prov.addAttributes([QgsField(n, t) for n, t in fields_spec])
        lyr.updateFields()
    feats = []
    for attrs, wkt in rows:
        f = QgsFeature(lyr.fields())
        if attrs:
            f.setAttributes(attrs)
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        feats.append(f)
    prov.addFeatures(feats)
    lyr.updateExtents()
    return lyr


def main():
    app = QgsApplication([], False)
    app.initQgis()

    from topoaudit.core.models import TopologyError, TopologyRule
    from topoaudit.topology import RuleRegistry
    from topoaudit.topology.fixer import apply_fixes
    from topoaudit.ui.dock_widget import TopoAuditDockWidget
    from topoaudit.ui.rule_illustrations import RuleIllustrationWidget

    # 1. MIN_LINE_LENGTH + fix_delete_short_line
    line_lyr = _make_layer(
        "LineString?crs=EPSG:32750",
        "Roads",
        [("cls", QVariant.String)],
        [
            (["LOCAL"], "LINESTRING(0 0, 10 0)"),      # 10 m -> flagged (< 25 m)
            (["MAIN"], "LINESTRING(0 50, 100 50)"),    # 100 m -> ok
        ],
    )
    r_len = TopologyRule("R_LEN", "MIN_LINE_LENGTH", "Roads", params={"min_length": 25.0})
    errs_len = RuleRegistry.get("MIN_LINE_LENGTH").validate(line_lyr, r_len, "mem", "mem")
    assert len(errs_len) == 1 and errs_len[0].feature_id == "1", f"Unexpected len errs: {errs_len}"
    ok, fail, _ = apply_fixes(errs_len, "fix_delete_short_line", layer=line_lyr)
    assert ok == 1 and fail == 0 and line_lyr.featureCount() == 1
    print("[PASS] 1. MIN_LINE_LENGTH & fix_delete_short_line verified.")

    # 2. MIN_POLYGON_AREA + fix_merge_into_neighbor
    poly_lyr = _make_layer(
        "Polygon?crs=EPSG:32750",
        "Water",
        [("type", QVariant.String)],
        [
            (["LAKE"], "POLYGON((0 0, 100 0, 100 100, 0 100, 0 0))"),       # 10,000 m² -> ok
            (["SLIVER"], "POLYGON((100 0, 110 0, 110 10, 100 10, 100 0))"), # 100 m² touching -> flagged
            (["ISLAND"], "POLYGON((500 500, 510 500, 510 510, 500 510, 500 500))"),  # 100 m² isolated -> flagged
        ],
    )
    r_area = TopologyRule("R_AREA", "MIN_POLYGON_AREA", "Water", params={"min_area": 625.0})
    errs_area = RuleRegistry.get("MIN_POLYGON_AREA").validate(poly_lyr, r_area, "mem", "mem")
    assert len(errs_area) == 2, f"Expected 2 small polygons, got {len(errs_area)}"
    touching_err = [e for e in errs_area if e.feature_id == "2"]
    isolated_err = [e for e in errs_area if e.feature_id == "3"]
    ok_m, fail_m, _ = apply_fixes(touching_err, "fix_merge_into_neighbor", layer=poly_lyr)
    assert ok_m == 1 and fail_m == 0
    f1_area = poly_lyr.getFeature(1).geometry().area()
    assert abs(f1_area - 10100.0) < 1e-3, f"Expected merged area 10100, got {f1_area}"
    ok_d, fail_d, _ = apply_fixes(isolated_err, "fix_delete_small_polygon", layer=poly_lyr)
    assert ok_d == 1 and fail_d == 0 and poly_lyr.featureCount() == 1
    print("[PASS] 2. MIN_POLYGON_AREA, fix_merge_into_neighbor & fix_delete_small_polygon verified.")

    # 3. MIN_VERTEX_ANGLE (Line + Polygon) + fix_remove_spike_vertex
    spike_lyr = _make_layer(
        "LineString?crs=EPSG:32750",
        "Coastline",
        [],
        [
            ([], "LINESTRING(0 0, 50 0, 52 30, 54 0, 100 0)"),  # sharp spike at (52, 30) ~ 7.6 deg!
            ([], "LINESTRING(0 100, 50 100, 100 110)"),         # gentle bend ~ 168.7 deg -> ok
        ],
    )
    r_ang = TopologyRule("R_ANG", "MIN_VERTEX_ANGLE", "Coastline", params={"min_angle_deg": 60.0})
    errs_ang = RuleRegistry.get("MIN_VERTEX_ANGLE").validate(spike_lyr, r_ang, "mem", "mem")
    assert len(errs_ang) == 1 and errs_ang[0].feature_id == "1", f"Expected 1 spike, got {len(errs_ang)}"
    ok_s, fail_s, _ = apply_fixes(errs_ang, "fix_remove_spike_vertex", layer=spike_lyr)
    assert ok_s == 1 and fail_s == 0
    # Re-validate after removing spike -> 0 errors!
    errs_ang_after = RuleRegistry.get("MIN_VERTEX_ANGLE").validate(spike_lyr, r_ang, "mem", "mem")
    assert len(errs_ang_after) == 0, f"Spike should be gone, got {len(errs_ang_after)}"
    print("[PASS] 3. MIN_VERTEX_ANGLE & fix_remove_spike_vertex verified.")

    # 4. MIN_FEATURE_SPACING (parallel lines + same_attribute_field)
    par_lyr = _make_layer(
        "LineString?crs=EPSG:32750",
        "ParallelRoads",
        [("cls", QVariant.String)],
        [
            (["ARTERI"], "LINESTRING(0 0, 100 0)"),
            (["ARTERI"], "LINESTRING(0 15, 100 15)"),   # 15 m away, same cls -> flagged
            (["LOKAL"], "LINESTRING(0 25, 100 25)"),    # 10 m from #2, different cls -> ignored when same_attribute_field='cls'
        ],
    )
    r_sp_all = TopologyRule("R_SP1", "MIN_FEATURE_SPACING", "ParallelRoads", params={"min_distance": 25.0})
    errs_sp_all = RuleRegistry.get("MIN_FEATURE_SPACING").validate(par_lyr, r_sp_all, "mem", "mem")
    assert len(errs_sp_all) == 2, f"Expected 2 pairs without attr filter, got {len(errs_sp_all)}"

    r_sp_attr = TopologyRule(
        "R_SP2", "MIN_FEATURE_SPACING", "ParallelRoads",
        params={"min_distance": 25.0, "same_attribute_field": "cls"},
    )
    errs_sp_attr = RuleRegistry.get("MIN_FEATURE_SPACING").validate(par_lyr, r_sp_attr, "mem", "mem")
    assert len(errs_sp_attr) == 1 and errs_sp_attr[0].feature_id == "1" and errs_sp_attr[0].ref_feature_id == "2"
    print("[PASS] 4. MIN_FEATURE_SPACING (all pairs & same_attribute_field) verified.")

    # 5. All 19 registered rules render crisp vector illustrations
    all_meta = RuleRegistry.all_metadata()
    assert len(all_meta) == 19, f"Expected 19 registered rules, got {len(all_meta)}"
    ill = RuleIllustrationWidget()
    for m in all_meta:
        ill.set_rule(m.code, m.category)
        pix = ill.grab()
        assert not pix.isNull()
    print(f"[PASS] 5. All {len(all_meta)} topology rules registered & illustrated cleanly.")

    # 6. Incremental / Merge QC results + per-rule Result column + Clear Errors
    dw = TopoAuditDockWidget(None)
    rule1 = TopologyRule("R_001", "MIN_LINE_LENGTH", "Roads")
    rule2 = TopologyRule("R_002", "MIN_VERTEX_ANGLE", "Roads")
    dw.topology_rules = [rule1, rule2]
    dw._refresh_rule_table()
    assert dw.rule_table.item(0, 8).text() == "Pending"

    # Simulate Run 1 (rule1 only)
    dw._pending_run_rules = [rule1]
    dw._pending_merge = False
    e1 = TopologyError("s", "s", "Roads", "MIN_LINE_LENGTH", "1", "LineString", "WARNING", "short")
    dw._on_topo_finished([e1], {
        "total_errors": 1, "critical_errors": 0, "warning_errors": 1, "info_errors": 0,
        "rule_timings": [{"layer": "Roads", "rule_type": "MIN_LINE_LENGTH", "errors": 1, "duration_sec": 0.5, "status": "OK"}],
    })
    e1.status = "FIXED"
    assert "1 err" in dw.rule_table.item(0, 8).text()
    assert dw.rule_table.item(1, 8).text() == "Pending"

    # Simulate Run 2 (rule2 only, with Keep Results = True)
    dw._pending_run_rules = [rule2]
    dw._pending_merge = True
    e2 = TopologyError("s", "s", "Roads", "MIN_VERTEX_ANGLE", "2", "Point", "WARNING", "spike")
    dw._on_topo_finished([e2], {
        "total_errors": 1, "critical_errors": 0, "warning_errors": 1, "info_errors": 0,
        "rule_timings": [{"layer": "Roads", "rule_type": "MIN_VERTEX_ANGLE", "errors": 1, "duration_sec": 1.2, "status": "OK"}],
    })
    assert len(dw.topology_errors) == 2
    assert dw.topology_errors[0].status == "FIXED"  # Rule 1 FIXED status preserved!
    assert "1 err" in dw.rule_table.item(1, 8).text()

    # Clear Errors resets cleanly
    dw._clear_topology_errors()
    assert len(dw.topology_errors) == 0
    assert dw.rule_table.item(0, 8).text() == "Pending"
    print("[PASS] 6. Incremental / Merge QC, Result badges, and Clear Errors verified.")

    app.exitQgis()
    print("\nALL V2.1.0 FEATURE TESTS PASSED!")


if __name__ == "__main__":
    main()
