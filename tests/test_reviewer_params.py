"""
tests/test_reviewer_params.py
Unit tests for ArcGIS Data Reviewer-style advanced parameters in TopoAudit rules
and dynamic parameter UI in AddRuleDialog.
"""

import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from qgis.PyQt import QtCore, QtWidgets
from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsVectorLayer,
)


def _make_mem_layer(geom_type: str, fields_spec, feats_spec) -> QgsVectorLayer:
    lyr = QgsVectorLayer(f"{geom_type}?crs=EPSG:32749", "test_lyr", "memory")
    prov = lyr.dataProvider()
    if fields_spec:
        prov.addAttributes([QgsField(n, t) for n, t in fields_spec])
        lyr.updateFields()
    flds = lyr.fields()
    feats = []
    for wkt, attrs in feats_spec:
        f = QgsFeature(flds)
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        if attrs:
            f.setAttributes(attrs)
        feats.append(f)
    prov.addFeatures(feats)
    lyr.updateExtents()
    return lyr


def main():
    QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
    qgs = QgsApplication([], True)
    qgs.initQgis()

    from topoaudit.core.models import TopologyRule
    from topoaudit.topology.rules_line import (
        LineDanglesRule,
        LineIntersectRule,
        LineOverlapRule,
        LinePseudoNodesRule,
    )
    from topoaudit.topology.rules_point import PointDuplicatesRule
    from topoaudit.topology.rules_polygon import PolygonGapsRule, PolygonOverlapRule
    from topoaudit.ui.dialogs import AddRuleDialog

    # 1. MUST_NOT_HAVE_DANGLES: search_radius + max_overshoot
    # Main trunk (0,0)-(100,0), natural headwater branch (0,0)-(0,50) [50m away],
    # undershoot (20,20)-(20,1.5) [1.5m from trunk], overshoot tail (60,0)-(60,-1.2) [len 1.2m]
    lyr_d = _make_mem_layer(
        "LineString",
        [],
        [
            ("LineString (0 0, 100 0)", []),
            ("LineString (0 0, 0 50)", []),
            ("LineString (20 20, 20 1.5)", []),
            ("LineString (60 0, 60 -1.2)", []),
        ],
    )
    r_pure = TopologyRule("R1", "MUST_NOT_HAVE_DANGLES", "test_lyr", tolerance=0.001)
    e_pure = LineDanglesRule().validate(lyr_d, r_pure, "mem", "mem")
    assert len(e_pure) == 5, f"Pure dangles expected 5, got {len(e_pure)}"

    r_rad = TopologyRule("R2", "MUST_NOT_HAVE_DANGLES", "test_lyr", tolerance=0.001, params={"search_radius": 2.5})
    e_rad = LineDanglesRule().validate(lyr_d, r_rad, "mem", "mem")
    # Undershoot (20, 1.5) is 1.5m from trunk; overshoot (60, -1.2) is ALSO 1.2m from trunk!
    # Natural headwaters (100,0), (0,50), (20,20) are > 2.5m away -> ignored!
    assert len(e_rad) == 2, f"search_radius=2.5 expected 2 (undershoot+near-trunk), got {len(e_rad)}"

    # Test max_overshoot with a standalone short tail pointing away
    lyr_ov = _make_mem_layer(
        "LineString",
        [],
        [
            ("LineString (0 0, 100 0)", []),
            ("LineString (50 0, 50 1.8)", []),  # overshoot len 1.8m (other end connected at 50,0)
            ("LineString (80 0, 80 30)", []),   # long branch 30m -> NOT overshoot
        ],
    )
    r_ov = TopologyRule("R3", "MUST_NOT_HAVE_DANGLES", "test_lyr", tolerance=0.001, params={"max_overshoot": 2.0})
    e_ov = LineDanglesRule().validate(lyr_ov, r_ov, "mem", "mem")
    assert len(e_ov) == 1 and "Overshoot" in e_ov[0].description, f"Expected 1 overshoot, got {e_ov}"
    print("[PASS] 1. MUST_NOT_HAVE_DANGLES (search_radius & max_overshoot) verified.")

    # 2. LINE_MUST_NOT_HAVE_PSEUDO_NODES: attribute_fields + ignore_closed_loops
    lyr_p = _make_mem_layer(
        "LineString",
        [("NAMOBJ", QVariant.String)],
        [
            ("LineString (0 0, 10 0)", ["Jl. A"]),
            ("LineString (10 0, 20 0)", ["Jl. B"]),  # different name -> valid split!
            ("LineString (20 0, 30 0)", ["Jl. B"]),  # same name -> pseudo node!
        ],
    )
    e_p_all = LinePseudoNodesRule().validate(lyr_p, TopologyRule("R1", "LINE_MUST_NOT_HAVE_PSEUDO_NODES", "t"), "m", "m")
    assert len(e_p_all) == 2
    e_p_attr = LinePseudoNodesRule().validate(
        lyr_p,
        TopologyRule("R2", "LINE_MUST_NOT_HAVE_PSEUDO_NODES", "t", params={"attribute_fields": "namobj"}),
        "m",
        "m",
    )
    assert len(e_p_attr) == 1, f"Expected 1 pseudo node with attribute filter, got {len(e_p_attr)}"
    print("[PASS] 2. LINE_MUST_NOT_HAVE_PSEUDO_NODES (attribute_fields) verified.")

    # 3. POLYGON_GAPS: max_gap_area
    # Frame with a small 2x2=4m2 hole and a big 20x20=400m2 hole
    lyr_g = _make_mem_layer(
        "Polygon",
        [],
        [
            ("Polygon ((0 0, 50 0, 50 50, 0 50, 0 0), (5 5, 7 5, 7 7, 5 7, 5 5))", []),
            ("Polygon ((50 0, 100 0, 100 50, 50 50, 50 0), (60 10, 80 10, 80 30, 60 30, 60 10))", []),
        ],
    )
    e_g_all = PolygonGapsRule().validate(lyr_g, TopologyRule("R1", "POLYGON_GAPS", "t"), "m", "m")
    assert len(e_g_all) == 2
    e_g_sliver = PolygonGapsRule().validate(
        lyr_g, TopologyRule("R2", "POLYGON_GAPS", "t", params={"max_gap_area": 50.0}), "m", "m"
    )
    assert len(e_g_sliver) == 1, f"Expected 1 sliver gap <= 50 m², got {len(e_g_sliver)}"
    print("[PASS] 3. POLYGON_GAPS (max_gap_area) verified.")

    # 4. MUST_NOT_OVERLAP (min_overlap_area) & LINE_MUST_NOT_OVERLAP (min_overlap_length)
    lyr_po = _make_mem_layer(
        "Polygon",
        [],
        [
            ("Polygon ((0 0, 10 0, 10 10, 0 10, 0 0))", []),
            ("Polygon ((9 0, 20 0, 20 10, 9 10, 9 0))", []),  # overlap = 1x10 = 10 m²
        ],
    )
    assert len(PolygonOverlapRule().validate(lyr_po, TopologyRule("R1", "MUST_NOT_OVERLAP", "t"), "m", "m")) == 1
    assert len(PolygonOverlapRule().validate(lyr_po, TopologyRule("R2", "MUST_NOT_OVERLAP", "t", params={"min_overlap_area": 15.0}), "m", "m")) == 0

    lyr_lo = _make_mem_layer(
        "LineString",
        [],
        [
            ("LineString (0 0, 10 0)", []),
            ("LineString (8 0, 20 0)", []),  # overlap = 2 m
        ],
    )
    assert len(LineOverlapRule().validate(lyr_lo, TopologyRule("R1", "LINE_MUST_NOT_OVERLAP", "t"), "m", "m")) == 1
    assert len(LineOverlapRule().validate(lyr_lo, TopologyRule("R2", "LINE_MUST_NOT_OVERLAP", "t", params={"min_overlap_length": 5.0}), "m", "m")) == 0
    print("[PASS] 4. MUST_NOT_OVERLAP & LINE_MUST_NOT_OVERLAP min thresholds verified.")

    # 5. LINE_MUST_NOT_INTERSECT: z_level_field
    lyr_ix = _make_mem_layer(
        "LineString",
        [("ZLEVEL", QVariant.Int)],
        [
            ("LineString (0 5, 10 5)", [0]),
            ("LineString (5 0, 5 10)", [1]),  # overpass -> ignored when z_level_field="ZLEVEL"
        ],
    )
    assert len(LineIntersectRule().validate(lyr_ix, TopologyRule("R1", "LINE_MUST_NOT_INTERSECT", "t"), "m", "m")) == 1
    assert len(LineIntersectRule().validate(lyr_ix, TopologyRule("R2", "LINE_MUST_NOT_INTERSECT", "t", params={"z_level_field": "ZLEVEL"}), "m", "m")) == 0
    print("[PASS] 5. LINE_MUST_NOT_INTERSECT (z_level_field) verified.")

    # 6. POINT_DUPLICATES: same_attribute_field
    lyr_pt = _make_mem_layer(
        "Point",
        [("NAMOBJ", QVariant.String)],
        [
            ("Point (10 10)", ["School"]),
            ("Point (10 10.5)", ["Hospital"]),  # within 1m, different name
            ("Point (10 10.2)", ["School"]),    # within 1m, same name
        ],
    )
    assert len(PointDuplicatesRule().validate(lyr_pt, TopologyRule("R1", "POINT_DUPLICATES", "t", tolerance=1.0), "m", "m")) == 3
    assert len(PointDuplicatesRule().validate(lyr_pt, TopologyRule("R2", "POINT_DUPLICATES", "t", tolerance=1.0, params={"same_attribute_field": "NAMOBJ"}), "m", "m")) == 1
    print("[PASS] 6. POINT_DUPLICATES (same_attribute_field) verified.")

    # 7. AddRuleDialog dynamic Advanced Parameters UI (float + multi-select field dropdown)
    from topoaudit.ui.dialogs import MultiSelectFieldButton

    dlg = AddRuleDialog({
        "JaringanJalan": {"geom_type": "MultiLineString", "category": "LINE", "fields": ["NAMOBJ", "KELAS", "FCODE"]},
        "JaringanPerairan": {"geom_type": "MultiLineString", "category": "LINE", "fields": ["NAMOBJ", "FCODE", "ORDE"]},
    })
    for i in range(dlg.rule_list.count()):
        it = dlg.rule_list.item(i)
        if it.data(QtCore.Qt.UserRole).code == "MUST_NOT_HAVE_DANGLES":
            dlg.rule_list.setCurrentRow(i)
            it.setCheckState(QtCore.Qt.Checked)
            break
    assert not dlg.params_group.isHidden(), "Advanced Parameters group should be visible for MUST_NOT_HAVE_DANGLES"
    spins = dlg.params_group.findChildren(QtWidgets.QDoubleSpinBox)
    assert len(spins) == 2
    spins[0].setValue(2.5)

    # Also check Pseudo Nodes and select multiple fields via MultiSelectFieldButton
    for i in range(dlg.rule_list.count()):
        it = dlg.rule_list.item(i)
        if it.data(QtCore.Qt.UserRole).code == "LINE_MUST_NOT_HAVE_PSEUDO_NODES":
            dlg.rule_list.setCurrentRow(i)
            it.setCheckState(QtCore.Qt.Checked)
            break
    ms_btns = dlg.params_group.findChildren(MultiSelectFieldButton)
    assert len(ms_btns) == 1, "Expected MultiSelectFieldButton for attribute_fields"
    ms_btn = ms_btns[0]
    # Common fields (FCODE, NAMOBJ) appear first, then KELAS, ORDE
    listed = [ms_btn._list.item(k).text() for k in range(ms_btn._list.count())]
    assert listed[:2] == ["FCODE", "NAMOBJ"] and set(listed) == {"FCODE", "NAMOBJ", "KELAS", "ORDE"}, f"Unexpected fields: {listed}"
    ms_btn._list.item(0).setCheckState(QtCore.Qt.Checked)  # FCODE
    ms_btn._list.item(1).setCheckState(QtCore.Qt.Checked)  # NAMOBJ

    dlg.target_list.item(0).setCheckState(QtCore.Qt.Checked)
    dlg.target_list.item(1).setCheckState(QtCore.Qt.Checked)
    built = dlg.get_rules()
    assert len(built) == 4
    by_code = {}
    for r in built:
        by_code.setdefault(r.rule_type, []).append(r)
    assert all(r.params == {"search_radius": 2.5} for r in by_code["MUST_NOT_HAVE_DANGLES"])
    assert all(r.params == {"attribute_fields": "FCODE, NAMOBJ"} for r in by_code["LINE_MUST_NOT_HAVE_PSEUDO_NODES"])
    print("[PASS] 7. AddRuleDialog dynamic Advanced Parameters & MultiSelectFieldButton verified.")

    print("\nALL DATA REVIEWER PARAMETER TESTS PASSED!")
    lyr_d = lyr_ov = lyr_p = lyr_g = lyr_po = lyr_lo = lyr_ix = lyr_pt = None
    sys.stdout.flush()
    qgs.exitQgis()
    os._exit(0)


if __name__ == "__main__":
    main()
