"""
tests/benchmark_arcgis.py
Headless PyQGIS Native benchmark comparing TopoAudit v2 against ArcGIS Pro ground truth
on the Demak RTRW sample GDB.
"""

import os
import sys
import time

# Add repository root so 'topoaudit' is importable
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

DEFAULT_SAMPLE_DIR = os.environ.get(
    "TOPOAUDIT_SAMPLE_DIR",
    r"C:\Users\Lenovo\Documents\BIG_2026\08_PROTOTIPE\AUDIT_DATA\sampel_Topology",
)

from qgis.core import QgsApplication, QgsVectorLayer

from topoaudit.core.models import TopologyRule
from topoaudit.topology import RuleRegistry


def run_benchmark():
    QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
    qgs = QgsApplication([], False)
    qgs.initQgis()

    gdb_path = os.path.join(
        DEFAULT_SAMPLE_DIR,
        "2025_PETA_DASAR_RTRW_DEMAK_UPDATE_FEBRUARI.gdb",
    )
    gdb_name = os.path.basename(gdb_path)

    # Layer cache
    layers = {}
    def get_layer(name: str) -> QgsVectorLayer:
        if name not in layers:
            uri = f"{gdb_path}|layername={name}"
            lyr = QgsVectorLayer(uri, name, "ogr")
            if not lyr.isValid():
                raise RuntimeError(f"Failed to load layer: {uri}")
            layers[name] = lyr
        return layers[name]

    scenarios = [
        ("PERAIRAN_LN", "LINE_MUST_NOT_HAVE_PSEUDO_NODES", "31", 0.001, {}),
        ("PERAIRAN_LN", "LINE_MUST_NOT_INTERSECT", "35 pt + 2 ln (37)", 0.001, {}),
        ("PERAIRAN_LN", "LINE_MUST_NOT_OVERLAP", "2", 0.001, {}),
        ("PERAIRAN_LN", "MUST_NOT_SELF_INTERSECT", "0 pt + 9 ln (9)", 0.001, {}),
        ("PERAIRAN_LN", "LINE_MUST_NOT_SELF_OVERLAP", "9", 0.001, {}),
        ("PERAIRAN_LN", "MUST_BE_SINGLE_PART", "381", 0.0, {}),
        ("KONTUR_LN", "MUST_BE_SINGLE_PART", "53", 0.0, {}),
        ("PERAIRAN_AR", "MUST_NOT_OVERLAP", "1", 0.001, {}),
        ("PENUTUP_LAHAN_AR", "MUST_NOT_OVERLAP", "62", 0.001, {}),
        ("PENUTUP_LAHAN_AR", "POLYGON_GAPS", "3 int + 1 outer (4)", 0.001, {"include_outer_boundary": True}),
        ("TOPONIM_PT", "POINT_DUPLICATES", "435", 0.001, {}),
        ("TRANSPORTASI_LN", "MUST_BE_SINGLE_PART", "115", 0.0, {}),
        ("TRANSPORTASI_LN", "MUST_NOT_SELF_INTERSECT", "8 pt", 0.001, {}),
        ("TRANSPORTASI_LN", "LINE_MUST_NOT_HAVE_PSEUDO_NODES", "541", 0.001, {}),
        ("TRANSPORTASI_LN", "LINE_MUST_NOT_INTERSECT", "141 pt + 2 ln (143)", 0.001, {}),
        ("TRANSPORTASI_LN", "LINE_MUST_NOT_OVERLAP", "2", 0.001, {}),
    ]

    print(f"{'Layer':18s} | {'Rule':32s} | {'ArcGIS Pro':20s} | {'TopoAudit v2':18s} | {'Time':7s}")
    print("-" * 108)

    total_time = 0.0
    for idx, (lyr_name, rule_code, expected, tol, params) in enumerate(scenarios, 1):
        lyr = get_layer(lyr_name)
        rule_impl = RuleRegistry.get(rule_code)
        rule_cfg = TopologyRule(
            rule_id=f"B_{idx:02d}",
            rule_type=rule_code,
            target_layer=lyr_name,
            tolerance=tol,
            params=params,
        )
        t0 = time.perf_counter()
        errs = rule_impl.validate(lyr, rule_cfg, gdb_name, gdb_path)
        dt = time.perf_counter() - t0
        total_time += dt

        n_pt = sum(1 for e in errs if e.geom_type == "Point")
        n_ln = sum(1 for e in errs if e.geom_type == "LineString")
        n_pl = sum(1 for e in errs if e.geom_type == "Polygon")
        breakdown = f"{len(errs)} ({n_pt}p/{n_ln}l/{n_pl}a)"

        print(f"{lyr_name:18s} | {rule_code:32s} | {expected:20s} | {breakdown:18s} | {dt:6.2f}s", flush=True)

    print("-" * 108)
    print(f"Total benchmark time across all 16 scenarios: {total_time:.2f}s")
    print(f"Registered rules in RuleRegistry: {len(RuleRegistry.all_metadata())}")

    layers.clear()
    qgs.exitQgis()
    os._exit(0)


if __name__ == "__main__":
    run_benchmark()
