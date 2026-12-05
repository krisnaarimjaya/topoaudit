"""
exporters/report_exporter.py
Exports AuditRecord and TopologyError lists to CSV (stdlib) and Excel (.xlsx via openpyxl).
Zero dependency on pandas.
"""

from collections import defaultdict
import csv
from datetime import datetime
from typing import Any, Dict, List

from ..core.models import AuditRecord, TopologyError

try:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


def _style_worksheet(ws) -> None:
    """Apply clean header styling and auto column widths to an openpyxl worksheet."""
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_len = len(str(cell.value or ""))
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 60)

    ws.freeze_panes = "A2"


def export_audit_csv(records: List[AuditRecord], file_path: str) -> None:
    headers = [
        "source_name", "source_format", "feature_dataset", "layer_name",
        "geom_type", "dimension", "srid", "crs_name", "record_count",
        "primary_key", "global_id", "field_count", "qc_status", "source_path",
    ]
    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for r in records:
            writer.writerow([
                r.source_name, r.source_format, r.feature_dataset, r.layer_name,
                r.geom_type, r.dimension, r.srid, r.crs_name, r.record_count,
                r.primary_key, r.global_id, r.field_count, r.qc_status, r.source_path,
            ])


def export_audit_excel(records: List[AuditRecord], stats: Dict[str, int], file_path: str) -> None:
    if not HAS_OPENPYXL:
        raise ImportError("openpyxl is not installed in this Python environment.")

    wb = openpyxl.Workbook()

    # Sheet 1: Audit Details
    ws_detail = wb.active
    ws_detail.title = "Audit Details"
    ws_detail.append([
        "Source Name", "Format", "Feature Dataset", "Layer Name",
        "Geometry Type", "Dimension", "SRID", "CRS Name",
        "Record Count", "Primary Key", "GlobalID", "Field Count",
        "QC Status", "Source Path",
    ])
    for r in records:
        ws_detail.append([
            r.source_name, r.source_format, r.feature_dataset, r.layer_name,
            r.geom_type, r.dimension, r.srid, r.crs_name,
            r.record_count, r.primary_key, r.global_id, r.field_count,
            r.qc_status, r.source_path,
        ])
    _style_worksheet(ws_detail)

    # Sheet 2: Summary
    ws_sum = wb.create_sheet("QC Summary")
    ws_sum.append(["Metric", "Value"])
    ws_sum.append(["Audit Timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    ws_sum.append(["Total Sources", stats.get("total_sources", 0)])
    ws_sum.append(["Total Layers / Tables", stats.get("total_layers", len(records))])
    ws_sum.append(["Total Features / Records", stats.get("total_features", 0)])
    ws_sum.append(["Empty Layers (0 Records)", stats.get("empty_layers", 0)])
    ws_sum.append(["Layers Without SRID", stats.get("undefined_srid", 0)])
    ws_sum.append(["Engine", "TopoAudit (PyQGIS Native)"])
    _style_worksheet(ws_sum)

    wb.save(file_path)


def export_topology_csv(errors: List[TopologyError], file_path: str) -> None:
    headers = [
        "source_name", "layer_name", "rule_type", "severity", "status",
        "feature_id", "ref_feature_id", "ref_layer_name",
        "geom_type", "crs_auth_id", "coord_x", "coord_y", "description",
    ]
    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for e in errors:
            writer.writerow([
                e.source_name, e.layer_name, e.rule_type, e.severity, e.status,
                e.feature_id, e.ref_feature_id, e.ref_layer_name,
                e.geom_type, e.crs_auth_id, e.coord_x, e.coord_y, e.description,
            ])


def export_topology_excel(errors: List[TopologyError], stats: Dict[str, Any], file_path: str) -> None:
    if not HAS_OPENPYXL:
        raise ImportError("openpyxl is not installed in this Python environment.")

    wb = openpyxl.Workbook()

    # Sheet 1: Topology Errors
    ws_err = wb.active
    ws_err.title = "Topology Errors"
    ws_err.append([
        "Source Name", "Layer Name", "Rule Type", "Severity", "Status",
        "FID A", "FID B", "Reference Layer", "Error Geometry",
        "CRS", "Coord X", "Coord Y", "Description",
    ])
    for e in errors:
        ws_err.append([
            e.source_name, e.layer_name, e.rule_type, e.severity, e.status,
            str(e.feature_id),
            str(e.ref_feature_id) if e.ref_feature_id is not None else "",
            e.ref_layer_name or "",
            e.geom_type, e.crs_auth_id, e.coord_x, e.coord_y, e.description,
        ])
    _style_worksheet(ws_err)

    # Sheet 2: Summary & Breakdown by Layer / Rule
    ws_sum = wb.create_sheet("Summary")
    crit_cnt = sum(1 for e in errors if e.severity == "CRITICAL")
    warn_cnt = sum(1 for e in errors if e.severity == "WARNING")
    info_cnt = sum(1 for e in errors if e.severity == "INFO")
    open_cnt = sum(1 for e in errors if e.status == "OPEN")
    fixed_cnt = sum(1 for e in errors if e.status == "FIXED")
    exc_cnt = sum(1 for e in errors if e.status == "EXCEPTION")

    ws_sum.append(["Metric", "Value"])
    ws_sum.append(["Validation Timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    ws_sum.append(["Exported Errors", len(errors)])
    ws_sum.append(["Critical Errors", crit_cnt])
    ws_sum.append(["Warning Errors", warn_cnt])
    ws_sum.append(["Info Errors", info_cnt])
    ws_sum.append(["Status: OPEN", open_cnt])
    ws_sum.append(["Status: FIXED", fixed_cnt])
    ws_sum.append(["Status: EXCEPTION", exc_cnt])
    if "duration_sec" in stats:
        ws_sum.append(["Total Validation Duration (s)", stats.get("duration_sec", 0.0)])
    ws_sum.append(["Engine", "TopoAudit (PyQGIS Native)"])

    # Breakdown table by (Layer Name, Rule Type)
    ws_sum.append([])
    sec_row = ws_sum.max_row + 1
    ws_sum.append([
        "Layer Name", "Rule Type", "Total", "Critical", "Warning", "Info", "Open", "Fixed", "Exception"
    ])
    sub_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    sub_font = Font(color="FFFFFF", bold=True)
    for cell in ws_sum[sec_row]:
        cell.fill = sub_fill
        cell.font = sub_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    grouped: Dict[tuple, List[TopologyError]] = defaultdict(list)
    for e in errors:
        grouped[(e.layer_name, e.rule_type)].append(e)

    for (lyr_name, r_type), bucket in sorted(grouped.items()):
        ws_sum.append([
            lyr_name,
            r_type,
            len(bucket),
            sum(1 for e in bucket if e.severity == "CRITICAL"),
            sum(1 for e in bucket if e.severity == "WARNING"),
            sum(1 for e in bucket if e.severity == "INFO"),
            sum(1 for e in bucket if e.status == "OPEN"),
            sum(1 for e in bucket if e.status == "FIXED"),
            sum(1 for e in bucket if e.status == "EXCEPTION"),
        ])

    # Optional Rule Execution Timings table (from runner stats)
    timings = stats.get("rule_timings") or []
    if timings:
        ws_sum.append([])
        t_row = ws_sum.max_row + 1
        ws_sum.append(["Source", "Layer", "Rule", "Features", "Errors", "Duration (s)", "Status"])
        for cell in ws_sum[t_row]:
            cell.fill = sub_fill
            cell.font = sub_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for t in timings:
            ws_sum.append([
                t.get("source", ""),
                t.get("layer", ""),
                t.get("rule_type", ""),
                t.get("features", 0),
                t.get("errors", 0),
                t.get("duration_sec", 0.0),
                t.get("status", ""),
            ])

    _style_worksheet(ws_sum)

    wb.save(file_path)
