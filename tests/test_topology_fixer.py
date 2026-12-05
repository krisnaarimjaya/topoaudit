"""
tests/test_topology_fixer.py
Unit tests for interactive Undo-safe topology repair actions in topoaudit/topology/fixer.py.
"""

import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsVectorLayer,
)


def _make_layer(geom_type: str, feats_spec, fields_spec=None) -> QgsVectorLayer:
    lyr = QgsVectorLayer(f"{geom_type}?crs=EPSG:32749", "test_fix", "memory")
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
    qgs = QgsApplication([], False)
    qgs.initQgis()

    from topoaudit.core.models import TopologyError
    from topoaudit.topology.fixer import apply_fixes, get_available_fixes

    # 1. Duplicate vertices + Undo verification
    lyr_dv = _make_layer("LineString", [("LineString (0 0, 5 0, 5 0.0001, 10 0)", [])])
    fid = next(lyr_dv.getFeatures()).id()
    err_dv = TopologyError("m", "m", "test_fix", "DUPLICATE_VERTEX", fid, "WARNING", "dup", coord_x=5.0, coord_y=0.0001)
    fixed, failed, _ = apply_fixes([err_dv], "fix_remove_dup_vertices", layer=lyr_dv, tolerance=0.001)
    assert fixed == 1 and failed == 0 and err_dv.status == "FIXED"
    assert len(lyr_dv.getFeature(fid).geometry().asPolyline()) == 3
    # Verify native QGIS Undo restores original 4 vertices!
    lyr_dv.undoStack().undo()
    assert len(lyr_dv.getFeature(fid).geometry().asPolyline()) == 4
    print("[PASS] 1. fix_remove_dup_vertices + native QGIS Undo verified.")

    # 2. Explode multipart -> singlepart
    lyr_mp = _make_layer(
        "MultiLineString",
        [("MultiLineString ((0 0, 10 0), (20 0, 30 0))", ["River A"])],
        [("NAME", QVariant.String)],
    )
    fid = next(lyr_mp.getFeatures()).id()
    err_mp = TopologyError("m", "m", "test_fix", "MUST_BE_SINGLE_PART", fid, "WARNING", "mp")
    fixed, failed, _ = apply_fixes([err_mp], "fix_explode_singlepart", layer=lyr_mp)
    assert fixed == 1 and lyr_mp.featureCount() == 2
    assert all(f["NAME"] == "River A" for f in lyr_mp.getFeatures())
    print("[PASS] 2. fix_explode_singlepart (with attribute copy) verified.")

    # 3. Snap undershoot dangle to nearest line
    lyr_dn = _make_layer(
        "LineString",
        [
            ("LineString (0 0, 100 0)", []),
            ("LineString (20 20, 20 1.5)", []),
        ],
    )
    fids = [f.id() for f in lyr_dn.getFeatures()]
    err_dn = TopologyError("m", "m", "test_fix", "LINE_DANGLE", fids[1], "WARNING", "undershoot", coord_x=20.0, coord_y=1.5)
    fixed, failed, _ = apply_fixes([err_dn], "fix_snap_dangle", layer=lyr_dn, search_radius=5.0)
    assert fixed == 1
    snapped_g = lyr_dn.getFeature(fids[1]).geometry()
    assert lyr_dn.getFeature(fids[0]).geometry().distance(snapped_g) < 1e-6
    # 3b. Trim overshoot tail at intersection (keeps main road intact, removes only short overshoot tail!)
    lyr_tr = _make_layer(
        "LineString",
        [
            ("LineString (0 20, 100 20)", []),   # Main road
            ("LineString (20 0, 20 22)", []),    # Branch road overshooting 2m past y=20 to y=22
        ],
    )
    tr_fids = [f.id() for f in lyr_tr.getFeatures()]
    err_tr = TopologyError("m", "m", "test_fix", "LINE_DANGLE", tr_fids[1], "WARNING", "overshoot", coord_x=20.0, coord_y=22.0)
    fixed, failed, _ = apply_fixes([err_tr], "fix_trim_overshoot", layer=lyr_tr)
    assert fixed == 1 and lyr_tr.featureCount() == 2
    trimmed_g = lyr_tr.getFeature(tr_fids[1]).geometry()
    assert abs(trimmed_g.length() - 20.0) < 1e-6, f"Expected trimmed length 20.0, got {trimmed_g.length()}"
    print("[PASS] 3b. fix_trim_overshoot trimmed only the 2m tail and preserved the 20m main line.")

    # 4. Merge pseudo node (keep FID A attributes)
    lyr_ps = _make_layer(
        "LineString",
        [
            ("LineString (0 0, 10 0)", ["Road A"]),
            ("LineString (10 0, 20 0)", ["Road B"]),
        ],
        [("NAME", QVariant.String)],
    )
    fids = [f.id() for f in lyr_ps.getFeatures()]
    err_ps = TopologyError("m", "m", "test_fix", "LINE_MUST_NOT_HAVE_PSEUDO_NODES", fids[0], "WARNING", "pseudo", ref_feature_id=fids[1])
    fixed, failed, _ = apply_fixes([err_ps], "fix_merge_keep_a", layer=lyr_ps)
    assert fixed == 1 and lyr_ps.featureCount() == 1
    merged_f = next(lyr_ps.getFeatures())
    assert merged_f["NAME"] == "Road A" and abs(merged_f.geometry().length() - 20.0) < 1e-6
    print("[PASS] 4. fix_merge_keep_a merged lines and preserved FID A attributes.")

    # 5. Polygon overlap subtract A
    lyr_po = _make_layer(
        "Polygon",
        [
            ("Polygon ((0 0, 10 0, 10 10, 0 10, 0 0))", []),
            ("Polygon ((8 0, 20 0, 20 10, 8 10, 8 0))", []),
        ],
    )
    fids = [f.id() for f in lyr_po.getFeatures()]
    err_po = TopologyError("m", "m", "test_fix", "POLYGON_OVERLAP", fids[0], "CRITICAL", "ov", ref_feature_id=fids[1])
    fixed, failed, _ = apply_fixes([err_po], "fix_subtract_a", layer=lyr_po)
    assert fixed == 1 and abs(lyr_po.getFeature(fids[0]).geometry().area() - 80.0) < 1e-6
    print("[PASS] 5. fix_subtract_a clipped polygon overlap cleanly.")

    # 6. Create polygon in gap
    lyr_gp = _make_layer("Polygon", [("Polygon ((0 0, 10 0, 10 10, 0 10, 0 0))", [])])
    err_gp = TopologyError(
        "m", "m", "test_fix", "POLYGON_GAP", "GAP_001", "WARNING", "gap",
        geometry_wkt="Polygon ((10 0, 12 0, 12 10, 10 10, 10 0))", geom_type="Polygon"
    )
    fixed, failed, _ = apply_fixes([err_gp], "fix_create_gap_poly", layer=lyr_gp)
    assert fixed == 1 and lyr_gp.featureCount() == 2
    print("[PASS] 6. fix_create_gap_poly created new gap polygon.")

    # 7. Split crossing lines
    lyr_ix = _make_layer(
        "LineString",
        [
            ("LineString (0 5, 10 5)", []),
            ("LineString (5 0, 5 10)", []),
        ],
    )
    fids = [f.id() for f in lyr_ix.getFeatures()]
    err_ix = TopologyError("m", "m", "test_fix", "LINE_INTERSECTION", fids[0], "CRITICAL", "ix", coord_x=5.0, coord_y=5.0, ref_feature_id=fids[1])
    fixed, failed, _ = apply_fixes([err_ix], "fix_split_lines", layer=lyr_ix)
    assert fixed == 1 and lyr_ix.featureCount() == 4
    print("[PASS] 7. fix_split_lines split both crossing lines into 4 segments.")

    # 8. Repair invalid bowtie polygon + delete duplicate point
    lyr_ogc = _make_layer("Polygon", [("Polygon ((0 0, 10 10, 10 0, 0 10, 0 0))", [])])
    fid = next(lyr_ogc.getFeatures()).id()
    err_ogc = TopologyError("m", "m", "test_fix", "OGC_INVALID_GEOMETRY", fid, "CRITICAL", "bowtie")
    fixed, failed, _ = apply_fixes([err_ogc], "fix_make_valid", layer=lyr_ogc)
    assert fixed == 1 and lyr_ogc.getFeature(fid).geometry().isGeosValid()

    lyr_pt = _make_layer("Point", [("Point (5 5)", []), ("Point (5 5)", [])])
    fids = [f.id() for f in lyr_pt.getFeatures()]
    err_pt = TopologyError("m", "m", "test_fix", "POINT_DUPLICATE", fids[0], "WARNING", "dup", ref_feature_id=fids[1])
    fixed, failed, _ = apply_fixes([err_pt], "fix_delete_dup_b", layer=lyr_pt)
    assert fixed == 1 and lyr_pt.featureCount() == 1
    assert len(get_available_fixes("LINE_DANGLE")) == 3
    print("[PASS] 8. fix_make_valid, fix_delete_dup_b, and fix registry verified.")

    print("\nALL TOPOLOGY FIXER TESTS PASSED!")
    lyr_dv = lyr_mp = lyr_dn = lyr_tr = lyr_ps = lyr_po = lyr_gp = lyr_ix = lyr_ogc = lyr_pt = None
    sys.stdout.flush()
    qgs.exitQgis()
    os._exit(0)


if __name__ == "__main__":
    main()
