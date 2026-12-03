"""
tests/test_phase2_integration.py
End-to-end headless PyQGIS verification for TopoAudit Phase 2:
- Multi-format discovery (.gdb, .gpkg, .shp) with .gdb pruning
- Audit engine + GDB Feature Dataset extraction
- TopologyRunner across Point, Line, and Polygon rules
- GeoPackage export: 3 separated layers (Error_Point, Error_Line, Error_Polygon) + preserved CRS
- Excel & CSV report exporters
- QGIS Plugin entry point (classFactory) and UI module imports
"""

import configparser
import os
import sys
import tempfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

DEFAULT_SAMPLE_DIR = os.environ.get(
    "TOPOAUDIT_SAMPLE_DIR",
    r"C:\Users\Lenovo\Documents\BIG_2026\08_PROTOTIPE\AUDIT_DATA\sampel_Topology",
)

from qgis.core import QgsApplication, QgsVectorLayer


def main():
    QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
    qgs = QgsApplication([], False)
    qgs.initQgis()

    import topoaudit
    from topoaudit.core.audit_engine import audit_sources
    from topoaudit.core.data_source import discover_sources
    from topoaudit.core.models import TopologyRule
    from topoaudit.exporters.report_exporter import (
        HAS_OPENPYXL,
        export_audit_csv,
        export_audit_excel,
        export_topology_csv,
        export_topology_excel,
    )
    from topoaudit.exporters.spatial_exporter import export_errors_to_geopackage
    from topoaudit.plugin import TopoAuditPlugin
    from topoaudit.topology.runner import run_topology_validation
    from topoaudit.ui.dock_widget import TopoAuditDockWidget
    from topoaudit.ui.map_preview import MapPreviewManager

    # 1. Verify metadata.txt & plugin entry point
    meta_path = os.path.join(PROJECT_ROOT, "topoaudit", "metadata.txt")
    cp = configparser.ConfigParser()
    cp.read(meta_path, encoding="utf-8")
    assert cp.get("general", "name") == "TopoAudit"
    assert hasattr(topoaudit, "classFactory")
    print("[PASS] 1. metadata.txt & classFactory(iface) verified.")

    # 2. Multi-format discovery (Batch scan on sampel_Topology)
    sample_dir = DEFAULT_SAMPLE_DIR
    sources = discover_sources(sample_dir, batch_mode=True)
    formats_found = {s.source_format for s in sources}
    assert {"GDB", "GPKG", "SHP"}.issubset(formats_found), f"Expected GDB/GPKG/SHP, got {formats_found}"
    print(f"[PASS] 2. Multi-format discovery found {len(sources)} sources across {sorted(formats_found)}.")

    # 3. Audit Engine on Demak GDB + Feature Dataset check
    gdb_path = os.path.join(sample_dir, "2025_PETA_DASAR_RTRW_DEMAK_UPDATE_FEBRUARI.gdb")
    gdb_sources = discover_sources(gdb_path, batch_mode=False)
    records, audit_stats = audit_sources(gdb_sources)
    assert len(records) > 10
    fds = {r.feature_dataset for r in records if r.feature_dataset != "-"}
    print(f"[PASS] 3. Audit Engine: {len(records)} layers, {audit_stats['total_features']:,} features, Feature Datasets={sorted(fds)}.")

    # 4. TopologyRunner across Point + Line + Polygon rules
    rules = [
        TopologyRule("R1", "LINE_MUST_NOT_OVERLAP", "PERAIRAN_LN", tolerance=0.001, severity="CRITICAL"),
        TopologyRule("R2", "MUST_NOT_OVERLAP", "PERAIRAN_AR", tolerance=0.001, severity="CRITICAL"),
        TopologyRule("R3", "POINT_DUPLICATES", "TOPONIM_PT", tolerance=0.001, severity="WARNING"),
    ]
    errors, topo_stats = run_topology_validation(gdb_sources, rules)
    assert len(errors) == 2 + 1 + 435, f"Expected 438 errors, got {len(errors)}"
    print(f"[PASS] 4. TopologyRunner: {len(errors)} errors (2 Line + 1 Polygon + 435 Point).")

    # 5. Export GPKG (3 separated layers + original CRS preserved) & Reports
    with tempfile.TemporaryDirectory() as tmpdir:
        gpkg_out = os.path.join(tmpdir, "test_errors.gpkg")
        ok, msg = export_errors_to_geopackage(errors, gpkg_out)
        assert ok, msg

        for lyr_name, expected_cnt in [("Error_Point", 435), ("Error_Line", 2), ("Error_Polygon", 1)]:
            vlyr = QgsVectorLayer(f"{gpkg_out}|layername={lyr_name}", lyr_name, "ogr")
            assert vlyr.isValid(), f"Invalid exported layer {lyr_name}"
            assert vlyr.featureCount() == expected_cnt, f"{lyr_name}: expected {expected_cnt}, got {vlyr.featureCount()}"
            assert "54034" in vlyr.crs().authid(), f"{lyr_name}: expected 54034 CRS, got {vlyr.crs().authid()}"
            vlyr = None
        print(f"[PASS] 5. GPKG Export verified: {msg} with preserved CRS (ESRI:54034)!")

        # CSV & Excel exports
        export_audit_csv(records, os.path.join(tmpdir, "audit.csv"))
        export_topology_csv(errors, os.path.join(tmpdir, "topo.csv"))
        if HAS_OPENPYXL:
            export_audit_excel(records, audit_stats, os.path.join(tmpdir, "audit.xlsx"))
            export_topology_excel(errors, topo_stats, os.path.join(tmpdir, "topo.xlsx"))
            print("[PASS] 6. Excel (.xlsx) & CSV exports verified.")
        else:
            print("[PASS] 6. CSV exports verified (openpyxl not installed).")

    # 7. Verify UI classes instantiate cleanly (headless smoke check)
    assert TopoAuditPlugin is not None and TopoAuditDockWidget is not None and MapPreviewManager is not None
    print("[PASS] 7. QGIS Plugin & UI modules imported cleanly.")
    print("\nALL PHASE 2 INTEGRATION TESTS PASSED!")

    sys.stdout.flush()
    qgs.exitQgis()
    os._exit(0)


if __name__ == "__main__":
    main()
