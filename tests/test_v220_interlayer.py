"""
tests/test_v220_interlayer.py
Automated PyQGIS verification for TopoAudit v2.2.0 (6 Advanced Inter-Layer Rules):
1. INTER_LINE_MUST_NOT_INTERSECT_POLYGON (crosses, wholly inside, allow_boundary_touch)
2. INTER_LINE_MUST_BE_COVERED_BY_POLYGON (full & only_intersecting_lines mode)
3. INTER_LINE_MAX_CROSSINGS (contour vs river multi-crossing detection)
4. INTER_POLYGON_MUST_NOT_OVERLAP_LAYER (inter-layer polygon disjoint check)
5. INTER_POLYGON_MATCH_OVERLAP (min_overlap_pct >= 90%)
6. INTER_POINT_MUST_COINCIDE_POINT (tolerance check)
7. All 25 topology rules registered & illustrated cleanly
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from qgis.core import (
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsVectorLayer,
)


def _make_layer(geom_uri: str, name: str, wkts):
    lyr = QgsVectorLayer(geom_uri, name, "memory")
    prov = lyr.dataProvider()
    feats = []
    for wkt in wkts:
        f = QgsFeature()
        f.setGeometry(QgsGeometry.fromWkt(wkt))
        feats.append(f)
    prov.addFeatures(feats)
    lyr.updateExtents()
    return lyr


def main():
    app = QgsApplication([], False)
    app.initQgis()

    from topoaudit.core.models import TopologyRule
    from topoaudit.topology import RuleRegistry
    from topoaudit.ui.rule_illustrations import RuleIllustrationWidget

    # 1. INTER_LINE_MUST_NOT_INTERSECT_POLYGON
    lake_lyr = _make_layer("Polygon?crs=EPSG:32750", "Lake", [
        "POLYGON((0 0, 100 0, 100 100, 0 100, 0 0))",
    ])
    contour_lyr = _make_layer("LineString?crs=EPSG:32750", "Contour", [
        "LINESTRING(-20 50, 120 50)",   # FID 1: crosses lake -> flagged
        "LINESTRING(20 20, 80 20)",     # FID 2: wholly inside lake -> flagged
        "LINESTRING(0 100, 100 100)",   # FID 3: touches boundary only -> allowed when allow_boundary_touch=True
        "LINESTRING(200 0, 200 100)",   # FID 4: completely outside -> ok
    ])
    r1 = TopologyRule("R1", "INTER_LINE_MUST_NOT_INTERSECT_POLYGON", "Contour", reference_layer="Lake", params={"allow_boundary_touch": True})
    e1 = RuleRegistry.get("INTER_LINE_MUST_NOT_INTERSECT_POLYGON").validate(contour_lyr, r1, "s", "s", layer_b=lake_lyr)
    assert {e.feature_id for e in e1} == {"1", "2"}, f"Expected FIDs 1,2, got {[e.feature_id for e in e1]}"
    print("[PASS] 1. INTER_LINE_MUST_NOT_INTERSECT_POLYGON verified (crosses + wholly inside + boundary touch).")

    # 2. INTER_LINE_MUST_BE_COVERED_BY_POLYGON
    road_poly = _make_layer("Polygon?crs=EPSG:32750", "RoadPoly", [
        "POLYGON((0 0, 100 0, 100 20, 0 20, 0 0))",
    ])
    road_line = _make_layer("LineString?crs=EPSG:32750", "RoadLine", [
        "LINESTRING(10 10, 90 10)",     # FID 1: fully inside -> ok
        "LINESTRING(50 10, 130 10)",    # FID 2: sticks out 30m -> flagged
        "LINESTRING(200 10, 250 10)",   # FID 3: completely outside -> flagged unless only_intersecting_lines=True
    ])
    r2_all = TopologyRule("R2A", "INTER_LINE_MUST_BE_COVERED_BY_POLYGON", "RoadLine", reference_layer="RoadPoly", params={"only_intersecting_lines": False})
    e2_all = RuleRegistry.get("INTER_LINE_MUST_BE_COVERED_BY_POLYGON").validate(road_line, r2_all, "s", "s", layer_b=road_poly)
    assert {e.feature_id for e in e2_all} == {"2", "3"}, f"Expected 2,3, got {[e.feature_id for e in e2_all]}"

    r2_int = TopologyRule("R2B", "INTER_LINE_MUST_BE_COVERED_BY_POLYGON", "RoadLine", reference_layer="RoadPoly", params={"only_intersecting_lines": True})
    e2_int = RuleRegistry.get("INTER_LINE_MUST_BE_COVERED_BY_POLYGON").validate(road_line, r2_int, "s", "s", layer_b=road_poly)
    assert {e.feature_id for e in e2_int} == {"2"}, f"Expected 2 only, got {[e.feature_id for e in e2_int]}"

    # Bengawan Solo scenario: continuous river passing through 2 separate water body polygons + 1 tributary + 1 drift bulge
    river_bodies = _make_layer("Polygon?crs=EPSG:32750", "WaterBodies", [
        "POLYGON((100 0, 200 0, 200 20, 100 20, 100 0))",   # Polygon 1
        "POLYGON((300 0, 400 0, 400 20, 300 20, 300 0))",   # Polygon 2 (100m narrow MMU gap between them)
    ])
    river_net = _make_layer("LineString?crs=EPSG:32750", "RiverNet", [
        # FID 1: continuous river from mountain (0,10) -> poly1 -> narrow gap -> poly2 -> sea (500,10) -> 0 errors!
        "LINESTRING(0 10, 500 10)",
        # FID 2: tributary from outside snapping into poly1 -> 0 errors!
        "LINESTRING(150 80, 150 10)",
        # FID 3: river that drifts/bulges OUTSIDE poly1 at (150, 35) then re-enters poly1 -> 1 ERROR!
        "LINESTRING(0 10, 130 10, 150 35, 170 10, 500 10)",
    ])
    r2_exc = TopologyRule(
        "R2C", "INTER_LINE_MUST_BE_COVERED_BY_POLYGON", "RiverNet",
        reference_layer="WaterBodies", params={"only_same_polygon_excursions": True},
    )
    e2_exc = RuleRegistry.get("INTER_LINE_MUST_BE_COVERED_BY_POLYGON").validate(river_net, r2_exc, "s", "s", layer_b=river_bodies)
    assert len(e2_exc) == 1 and e2_exc[0].feature_id == "3", f"Expected FID 3 only, got {e2_exc}"
    print("[PASS] 2. INTER_LINE_MUST_BE_COVERED_BY_POLYGON (full, intersecting & Bengawan Solo same-polygon excursion) verified.")

    # 3. INTER_LINE_MAX_CROSSINGS
    river_lyr = _make_layer("LineString?crs=EPSG:32750", "River", [
        "LINESTRING(0 50, 200 50)",
    ])
    cnt_lyr = _make_layer("LineString?crs=EPSG:32750", "Contour", [
        "LINESTRING(50 0, 50 100)",                                     # FID 1: crosses once -> ok
        "LINESTRING(10 0, 30 100, 70 0, 110 100)",                      # FID 2: crosses 3 times -> flagged
    ])
    r3 = TopologyRule("R3", "INTER_LINE_MAX_CROSSINGS", "Contour", reference_layer="River", params={"max_crossings": 1.0})
    e3 = RuleRegistry.get("INTER_LINE_MAX_CROSSINGS").validate(cnt_lyr, r3, "s", "s", layer_b=river_lyr)
    assert len(e3) == 1 and e3[0].feature_id == "2" and "3 time(s)" in e3[0].description, f"Unexpected: {e3}"
    print("[PASS] 3. INTER_LINE_MAX_CROSSINGS verified.")

    # 4. INTER_POLYGON_MUST_NOT_OVERLAP_LAYER
    poly_a = _make_layer("Polygon?crs=EPSG:32750", "LandCover", [
        "POLYGON((0 0, 50 0, 50 50, 0 50, 0 0))",         # FID 1: overlaps B by 20x50=1000 m2 -> flagged
        "POLYGON((200 0, 250 0, 250 50, 200 50, 200 0))", # FID 2: disjoint -> ok
    ])
    poly_b = _make_layer("Polygon?crs=EPSG:32750", "Exclusion", [
        "POLYGON((30 0, 100 0, 100 50, 30 50, 30 0))",
    ])
    r4 = TopologyRule("R4", "INTER_POLYGON_MUST_NOT_OVERLAP_LAYER", "LandCover", reference_layer="Exclusion")
    e4 = RuleRegistry.get("INTER_POLYGON_MUST_NOT_OVERLAP_LAYER").validate(poly_a, r4, "s", "s", layer_b=poly_b)
    assert len(e4) == 1 and e4[0].feature_id == "1" and e4[0].ref_feature_id == "1"
    print("[PASS] 4. INTER_POLYGON_MUST_NOT_OVERLAP_LAYER verified.")

    # 5. INTER_POLYGON_MATCH_OVERLAP (>= 90%)
    gen_water = _make_layer("Polygon?crs=EPSG:32750", "Water50k", [
        "POLYGON((0 0, 100 0, 100 100, 0 100, 0 0))",     # FID 1: 95% overlap -> ok
        "POLYGON((0 0, 100 0, 100 100, 0 100, 0 0))",     # Wait: test a shifted one below
    ])
    gen_water = _make_layer("Polygon?crs=EPSG:32750", "Water50k", [
        "POLYGON((0 0, 100 0, 100 100, 0 100, 0 0))",     # FID 1: 95% overlap with src -> ok
        "POLYGON((50 0, 150 0, 150 100, 50 100, 50 0))",  # FID 2: 45% overlap with src -> flagged (< 90%)
    ])
    src_water = _make_layer("Polygon?crs=EPSG:32750", "Water5k", [
        "POLYGON((0 0, 95 0, 95 100, 0 100, 0 0))",
    ])
    r5 = TopologyRule("R5", "INTER_POLYGON_MATCH_OVERLAP", "Water50k", reference_layer="Water5k", params={"min_overlap_pct": 90.0})
    e5 = RuleRegistry.get("INTER_POLYGON_MATCH_OVERLAP").validate(gen_water, r5, "s", "s", layer_b=src_water)
    assert len(e5) == 1 and e5[0].feature_id == "2", f"Unexpected: {e5}"
    print("[PASS] 5. INTER_POLYGON_MATCH_OVERLAP (>= 90%) verified.")

    # 6. INTER_POINT_MUST_COINCIDE_POINT
    relief_pts = _make_layer("Point?crs=EPSG:32750", "Relief", [
        "POINT(10 10)",      # FID 1: exact match -> ok
        "POINT(50 50.005)",  # FID 2: within 0.01 m -> ok
        "POINT(90 95)",      # FID 3: shifted 5 m away -> flagged
    ])
    elev_pts = _make_layer("Point?crs=EPSG:32750", "SpotElev", [
        "POINT(10 10)",
        "POINT(50 50)",
        "POINT(90 90)",
    ])
    r6 = TopologyRule("R6", "INTER_POINT_MUST_COINCIDE_POINT", "Relief", reference_layer="SpotElev", tolerance=0.01)
    e6 = RuleRegistry.get("INTER_POINT_MUST_COINCIDE_POINT").validate(relief_pts, r6, "s", "s", layer_b=elev_pts)
    assert len(e6) == 1 and e6[0].feature_id == "3", f"Unexpected: {e6}"
    print("[PASS] 6. INTER_POINT_MUST_COINCIDE_POINT verified.")

    # 7. All 25 topology rules registered & illustrated
    all_meta = RuleRegistry.all_metadata()
    assert len(all_meta) >= 25, f"Expected >= 25 rules, got {len(all_meta)}"
    ill = RuleIllustrationWidget()
    for m in all_meta:
        ill.set_rule(m.code, m.category)
        pix = ill.grab()
        assert not pix.isNull()
    print(f"[PASS] 7. All {len(all_meta)} topology rules registered & illustrated cleanly.")

    app.exitQgis()
    print("\nALL V2.2.0 INTER-LAYER TESTS PASSED!")


if __name__ == "__main__":
    main()
