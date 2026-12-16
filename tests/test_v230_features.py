"""
tests/test_v230_features.py
Automated PyQGIS verification suite for TopoAudit v2.3.0:
1. RuleRegistry count (26 built-in rules) & INTER_MAX_DISPLACEMENT metadata + illustration
2. INTER_MAX_DISPLACEMENT on Lines (VERTEX_TO_REF, split source segments, HAUSDORFF)
3. INTER_MAX_DISPLACEMENT on Points (0 m strict shift, match_attribute_field, flag_unmatched)
4. Schema & Domain Validator: structural checks (missing/extra layer, geom, SRID, missing field, type)
5. Schema & Domain Validator: attribute value checks (NOT NULL/empty, domain list, numeric interval/multiple_of, range)
6. Schema template export/import (JSON & reference GPKG) + Excel/CSV export + SchemaValidatorDialog UI smoke test
"""

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QVariant

qgs = QgsApplication([], True)
qgs.initQgis()

from topoaudit.core.audit_engine import audit_sources
from topoaudit.core.data_source import DataSourceItem, QGIS_PROJECT_SOURCE_ID
from topoaudit.core.models import TopologyRule
from topoaudit.core.schema_validator import (
    build_schema_template_from_records,
    export_schema_issues_csv,
    export_schema_issues_excel,
    load_schema_template,
    save_schema_template,
    validate_schema_and_domains,
    validate_schema_by_source,
)
from topoaudit.topology import RuleRegistry
from topoaudit.ui.dock_widget import TopoAuditDockWidget
from topoaudit.ui.rule_illustrations import RuleIllustrationWidget
from topoaudit.ui.schema_dialog import SchemaReportDialog, TemplateLayerMappingDialog


def _mem_layer(geom_type: str, crs: str, name: str, fields=None) -> QgsVectorLayer:
    lyr = QgsVectorLayer(f"{geom_type}?crs={crs}", name, "memory")
    assert lyr.isValid(), f"Failed to create memory layer {name}"
    if fields:
        lyr.dataProvider().addAttributes(fields)
        lyr.updateFields()
    return lyr


def _add_feat(lyr: QgsVectorLayer, wkt: str, attrs=None):
    f = QgsFeature(lyr.fields())
    f.setGeometry(QgsGeometry.fromWkt(wkt))
    if attrs:
        for k, v in attrs.items():
            f.setAttribute(k, v)
    ok, _ = lyr.dataProvider().addFeatures([f])
    assert ok, f"Failed to add feature to {lyr.name()}"


def test_1_registry_and_illustration():
    rules = RuleRegistry.all_metadata()
    assert len(rules) == 29, f"Expected 29 registered rules, got {len(rules)}"
    for code in ("INTER_MAX_DISPLACEMENT", "ATTR_NOT_NULL", "ATTR_DOMAIN_VALUES", "ATTR_NUMERIC_INTERVAL"):
        inst = RuleRegistry.get(code)
        assert inst is not None, f"{code} not registered"
        w = RuleIllustrationWidget()
        w.set_rule(code, inst.meta.category)
        pm = w.grab()
        assert not pm.isNull() and pm.width() > 0
    print("[PASS] Test 1: Registry (29 rules) & v2.3.0 vector illustrations")


def test_2_displacement_lines_vertex_and_hausdorff():
    # EPSG:32750 (metric UTM meters)
    ref_b = _mem_layer("LineString", "EPSG:32750", "RefLine")
    # Split source line: 0..50 and 50..100 along y=0
    _add_feat(ref_b, "LINESTRING(0 0, 50 0)")
    _add_feat(ref_b, "LINESTRING(50 0, 100 0)")

    eval_a = _mem_layer("LineString", "EPSG:32750", "EvalLine")
    # Feature 1: Generalized across both split source segments, max offset = 5 m (<= 15 m -> OK)
    _add_feat(eval_a, "LINESTRING(0 0, 50 5, 100 0)")
    # Feature 2: Excessive displacement, middle vertex shifted by 25 m (> 15 m -> FLAGGED)
    _add_feat(eval_a, "LINESTRING(0 0, 50 25, 100 0)")

    rule_inst = RuleRegistry.get("INTER_MAX_DISPLACEMENT")
    rule = TopologyRule(
        rule_id="R1",
        rule_type="INTER_MAX_DISPLACEMENT",
        target_layer="EvalLine",
        reference_layer="RefLine",
        tolerance=0.001,
        severity="WARNING",
        params={"max_displacement": 15.0, "search_radius": 50.0, "use_hausdorff": False},
    )
    errs = rule_inst.validate(eval_a, rule, "Mem", "mem", layer_b=ref_b)
    assert len(errs) == 1, f"Expected 1 displaced line in VERTEX_TO_REF mode, got {len(errs)}"
    assert "25.000 m" in errs[0].description, f"Unexpected desc: {errs[0].description}"
    assert errs[0].geom_type == "LineString", f"Expected LineString shift vector, got {errs[0].geom_type}"

    # Hausdorff mode
    rule_h = TopologyRule(
        rule_id="R2",
        rule_type="INTER_MAX_DISPLACEMENT",
        target_layer="EvalLine",
        reference_layer="RefLine",
        tolerance=0.001,
        severity="WARNING",
        params={"max_displacement": 15.0, "search_radius": 50.0, "use_hausdorff": True},
    )
    errs_h = rule_inst.validate(eval_a, rule_h, "Mem", "mem", layer_b=ref_b)
    assert len(errs_h) == 1, f"Expected 1 displaced line in HAUSDORFF mode, got {len(errs_h)}"

    # Cut-off narrow source bend (reverse B->A displacement): Ref has a 20m sharp spike, Eval cuts straight across
    ref_bend = _mem_layer("LineString", "EPSG:32750", "RefBend")
    _add_feat(ref_bend, "LINESTRING(0 0, 45 0, 50 20, 55 0, 100 0)")
    eval_chord = _mem_layer("LineString", "EPSG:32750", "EvalChord")
    _add_feat(eval_chord, "LINESTRING(0 0, 45 0, 55 0, 100 0)")
    rule_bend = TopologyRule(
        rule_id="R2b",
        rule_type="INTER_MAX_DISPLACEMENT",
        target_layer="EvalChord",
        reference_layer="RefBend",
        tolerance=0.001,
        severity="WARNING",
        params={"max_displacement": 15.0, "search_radius": 50.0, "use_hausdorff": True},
    )
    errs_bend = rule_inst.validate(eval_chord, rule_bend, "Mem", "mem", layer_b=ref_bend)
    assert len(errs_bend) == 1, f"Expected 1 reverse cut-off bend error, got {len(errs_bend)}"
    assert "20.000 m" in errs_bend[0].description, f"Unexpected bend desc: {errs_bend[0].description}"
    print("[PASS] Test 2: INTER_MAX_DISPLACEMENT on Lines (VERTEX_TO_REF + split segments + Bidirectional HAUSDORFF)")


def test_3_displacement_points_and_attr_match():
    ref_b = _mem_layer(
        "Point", "EPSG:32750", "RefPts",
        fields=[QgsField("CODE", QVariant.String)],
    )
    _add_feat(ref_b, "POINT(100 100)", {"CODE": "P1"})
    _add_feat(ref_b, "POINT(200 100)", {"CODE": "P2"})

    eval_a = _mem_layer(
        "Point", "EPSG:32750", "EvalPts",
        fields=[QgsField("CODE", QVariant.String)],
    )
    # P1: exact match (0 m)
    _add_feat(eval_a, "POINT(100 100)", {"CODE": "P1"})
    # P2: shifted by 3 m
    _add_feat(eval_a, "POINT(203 100)", {"CODE": "P2"})
    # P3: far away (unmatched)
    _add_feat(eval_a, "POINT(900 900)", {"CODE": "P3"})

    rule_inst = RuleRegistry.get("INTER_MAX_DISPLACEMENT")
    rule = TopologyRule(
        rule_id="R3",
        rule_type="INTER_MAX_DISPLACEMENT",
        target_layer="EvalPts",
        reference_layer="RefPts",
        tolerance=0.01,
        severity="CRITICAL",
        params={
            "max_displacement": 0.0,
            "search_radius": 20.0,
            "match_attribute_field": "CODE",
            "flag_unmatched": True,
        },
    )
    errs = rule_inst.validate(eval_a, rule, "Mem", "mem", layer_b=ref_b)
    assert len(errs) == 2, f"Expected 2 errors (1 shifted + 1 unmatched), got {len(errs)}"
    descs = " | ".join(e.description for e in errs)
    assert "3.000 m" in descs and "no matching feature" in descs
    print("[PASS] Test 3: INTER_MAX_DISPLACEMENT on Points (0m strict + attr match + unmatched)")


def test_4_and_5_schema_and_domain_validator():
    QgsProject.instance().removeAllMapLayers()

    contours = _mem_layer(
        "LineString", "EPSG:32750", "Contours",
        fields=[
            QgsField("FCODE", QVariant.String),
            QgsField("ELEV", QVariant.Double),
            QgsField("CLASS", QVariant.String),
        ],
    )
    # Valid feature
    _add_feat(contours, "LINESTRING(0 0, 10 0)", {"FCODE": "CN01", "ELEV": 100.0, "CLASS": "INDEX"})
    # NULL FCODE + non-multiple-of-20 ELEV (105.0) + invalid domain CLASS
    _add_feat(contours, "LINESTRING(0 10, 10 10)", {"FCODE": None, "ELEV": 105.0, "CLASS": "UNKNOWN"})
    # Empty string FCODE + negative ELEV (out of range [0, 5000])
    _add_feat(contours, "LINESTRING(0 20, 10 20)", {"FCODE": "   ", "ELEV": -20.0, "CLASS": "NORMAL"})

    extra_pts = _mem_layer("Point", "EPSG:4326", "ExtraPoints", fields=[QgsField("NAME", QVariant.String)])
    _add_feat(extra_pts, "POINT(110 -7)", {"NAME": "A"})

    QgsProject.instance().addMapLayer(contours)
    QgsProject.instance().addMapLayer(extra_pts)

    records, _ = audit_sources([DataSourceItem("Active QGIS Project", QGIS_PROJECT_SOURCE_ID, "QGIS_PROJECT")])
    assert len(records) == 2

    template = {
        "schema_version": "1.0",
        "strict_extra_layers": True,
        "layers": [
            {
                "layer_name": "Contours",
                "required": True,
                "geom_category": "LINE",
                "expected_srid": "EPSG:32750",
                "fields": [
                    {"name": "FCODE", "type": "STRING", "required": True, "not_null": True},
                    {
                        "name": "ELEV",
                        "type": "REAL",
                        "required": True,
                        "multiple_of": 20.0,
                        "min_value": 0.0,
                        "max_value": 5000.0,
                    },
                    {
                        "name": "CLASS",
                        "type": "STRING",
                        "required": True,
                        "allowed_values": ["INDEX", "NORMAL"],
                    },
                    {"name": "MISSING_COL", "type": "STRING", "required": True},
                ],
            },
            {
                "layer_name": "MissingPolygons",
                "required": True,
                "geom_category": "POLYGON",
                "fields": [],
            },
        ],
    }

    issues = validate_schema_and_domains(records, template)
    by_type = {iss.check_type: iss for iss in issues}

    assert "MISSING_LAYER" in by_type, f"Expected MISSING_LAYER, got {list(by_type)}"
    assert "EXTRA_LAYER" in by_type, f"Expected EXTRA_LAYER, got {list(by_type)}"
    assert "MISSING_FIELD" in by_type, f"Expected MISSING_FIELD, got {list(by_type)}"
    assert "NULL_VALUE" in by_type and by_type["NULL_VALUE"].affected_count == 2, (
        f"Expected 2 NULL/empty FCODE values, got {by_type.get('NULL_VALUE')}"
    )
    assert "DOMAIN_VIOLATION" in by_type and by_type["DOMAIN_VIOLATION"].affected_count == 1
    assert "INTERVAL_VIOLATION" in by_type and by_type["INTERVAL_VIOLATION"].affected_count == 1
    assert "RANGE_VIOLATION" in by_type and by_type["RANGE_VIOLATION"].affected_count == 1

    print("[PASS] Test 4 & 5: Schema structure & attribute domain/null/interval/range validation")
    return records, issues, contours


def test_6_template_io_exports_and_dialog(records, issues, contours_layer):
    with tempfile.TemporaryDirectory() as tmpdir:
        # 1. Build & save JSON template from records, reload & validate (0 issues expected)
        tpl = build_schema_template_from_records(records, strict_extra_layers=True)
        tpl_path = os.path.join(tmpdir, "schema.json")
        save_schema_template(tpl, tpl_path)
        reloaded = load_schema_template(tpl_path)
        self_issues = validate_schema_and_domains(records, reloaded)
        assert len(self_issues) == 0, f"Self-template should have 0 issues, got {self_issues}"

        # 2. Save a reference GPKG and load it directly as a schema template
        ref_gpkg = os.path.join(tmpdir, "ref.gpkg")
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = "Contours"
        err_code, err_msg = QgsVectorFileWriter.writeAsVectorFormatV3(
            contours_layer, ref_gpkg, QgsProject.instance().transformContext(), opts
        )[:2]
        assert err_code == QgsVectorFileWriter.WriterError.NoError, f"GPKG write failed: {err_msg}"
        gpkg_tpl = load_schema_template(ref_gpkg)
        assert any(l["layer_name"] == "Contours" for l in gpkg_tpl["layers"])

        # 3. Export CSV & Excel
        csv_path = os.path.join(tmpdir, "schema_qc.csv")
        xlsx_path = os.path.join(tmpdir, "schema_qc.xlsx")
        export_schema_issues_csv(issues, csv_path)
        export_schema_issues_excel(issues, xlsx_path)
        assert os.path.isfile(csv_path) and os.path.getsize(csv_path) > 0
        assert os.path.isfile(xlsx_path) and os.path.getsize(xlsx_path) > 0

        # 4. Test only_audited_layers & explicit target_layer pairing
        paired_tpl = {
            "schema_version": "1.0",
            "only_audited_layers": True,
            "layers": [
                {
                    "layer_name": "StandardContours",
                    "target_layer": "Contours",
                    "required": True,
                    "geom_category": "LINE",
                    "fields": [{"name": "ELEV", "type": "REAL", "required": True, "multiple_of": 20.0}],
                },
                {
                    "layer_name": "UnusedTemplateLayer",
                    "required": True,
                    "geom_category": "POLYGON",
                    "fields": [],
                },
            ],
        }
        paired_issues = validate_schema_and_domains(records, paired_tpl)
        p_types = {iss.check_type for iss in paired_issues}
        assert "MISSING_LAYER" not in p_types, f"only_audited_layers should skip UnusedTemplateLayer, got {p_types}"
        assert "INTERVAL_VIOLATION" in p_types, f"Expected INTERVAL_VIOLATION on paired Contours, got {p_types}"

        # 5. Tab 2 Attribute & Domain Topology Rules (spatial error geometry returned!)
        r_nn = TopologyRule(
            rule_id="A1", rule_type="ATTR_NOT_NULL", target_layer="Contours",
            severity="CRITICAL", params={"field_names": "FCODE, CLASS", "check_whitespace": True},
        )
        errs_nn = RuleRegistry.get("ATTR_NOT_NULL").validate(contours_layer, r_nn, "Mem", "mem")
        assert len(errs_nn) == 2, f"Expected 2 ATTR_NOT_NULL errors, got {len(errs_nn)}"
        assert errs_nn[0].geom_type == "LineString"
        assert "FCODE" in errs_nn[0].description

        r_dom = TopologyRule(
            rule_id="A2", rule_type="ATTR_DOMAIN_VALUES", target_layer="Contours",
            severity="WARNING", params={"field_name": "CLASS", "allowed_values": "INDEX, NORMAL"},
        )
        errs_dom = RuleRegistry.get("ATTR_DOMAIN_VALUES").validate(contours_layer, r_dom, "Mem", "mem")
        assert len(errs_dom) == 1, f"Expected 1 ATTR_DOMAIN_VALUES error, got {len(errs_dom)}"

        r_int = TopologyRule(
            rule_id="A3", rule_type="ATTR_NUMERIC_INTERVAL", target_layer="Contours",
            severity="WARNING", params={"field_name": "ELEV", "multiple_of": 20.0, "min_value": 0.0, "max_value": 5000.0},
        )
        errs_int = RuleRegistry.get("ATTR_NUMERIC_INTERVAL").validate(contours_layer, r_int, "Mem", "mem")
        assert len(errs_int) == 2, f"Expected 2 ATTR_NUMERIC_INTERVAL errors (105 & -20), got {len(errs_int)}"

        # 6. Multi-source structural schema check + SchemaReportDialog + 2-Tab DockWidget check
        by_src_issues = validate_schema_by_source(records, paired_tpl, structural_only=True)
        assert all(i.scope == "SCHEMA" for i in by_src_issues)

        rep_dlg = SchemaReportDialog(issues, template_label="schema.json")
        assert rep_dlg.table.rowCount() == len(issues)
        rep_dlg.close()

        map_dlg = TemplateLayerMappingDialog(paired_tpl["layers"], ["Contours", "ExtraPoints"])
        assert map_dlg.table.rowCount() == 2
        sel = map_dlg.get_selection()
        assert "StandardContours" in sel
        map_dlg.close()

        dock = TopoAuditDockWidget(None)
        assert dock.tabs.count() == 2, f"Expected clean 2-Tab DockWidget, got {dock.tabs.count()}"
        dock.close()

    print("[PASS] Test 6: Template JSON/GPKG I/O, Excel/CSV exports & SchemaValidatorDialog UI")


if __name__ == "__main__":
    test_1_registry_and_illustration()
    test_2_displacement_lines_vertex_and_hausdorff()
    test_3_displacement_points_and_attr_match()
    recs, iss, c_lyr = test_4_and_5_schema_and_domain_validator()
    test_6_template_io_exports_and_dialog(recs, iss, c_lyr)
    QgsProject.instance().removeAllMapLayers()
    qgs.exitQgis()
    print("\nALL v2.3.0 TESTS PASSED!")
