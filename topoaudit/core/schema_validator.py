"""
core/schema_validator.py
PyQGIS Native Schema Structure & Attribute Domain Validator for TopoAudit.

Supports:
- Comparing audited layers against a JSON schema template or a reference GPKG/GDB/SHP dataset
- Generating starter JSON schema templates from audited layers
- Structural checks: missing/extra layers, geometry category, expected SRID, missing fields, field types
- Fast NoGeometry attribute value scans:
  * NOT NULL / non-empty checks (e.g. mandatory classification codes)
  * Domain allowed-value list checks (case-sensitive or case-insensitive)
  * Numeric interval / multiple-of checks (e.g. contour elevation intervals 5/10/20/25 m)
  * Numeric min/max range checks
- Excel (.xlsx) & CSV report export
"""

import csv
from dataclasses import dataclass, asdict, field
import json
import logging
import math
import os
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from qgis.core import QgsFeatureRequest, QgsVectorLayer

from .audit_engine import audit_sources
from .data_source import discover_sources, open_vector_layer
from .models import AuditRecord


SCHEMA_CHECK_TYPES = frozenset({
    "MISSING_LAYER", "EXTRA_LAYER", "GEOM_MISMATCH",
    "SRID_MISMATCH", "MISSING_FIELD", "TYPE_MISMATCH",
})
DOMAIN_CHECK_TYPES = frozenset({
    "NULL_VALUE", "DOMAIN_VIOLATION", "INTERVAL_VIOLATION", "RANGE_VIOLATION",
})


@dataclass
class SchemaValidationIssue:
    """Single structural or attribute domain validation issue."""
    layer_name: str
    field_name: str
    check_type: str        # MISSING_LAYER, EXTRA_LAYER, GEOM_MISMATCH, SRID_MISMATCH,
                           # MISSING_FIELD, TYPE_MISMATCH, NULL_VALUE, DOMAIN_VIOLATION,
                           # INTERVAL_VIOLATION, RANGE_VIOLATION
    severity: str          # CRITICAL, WARNING, INFO
    affected_count: int
    sample_fids: str
    description: str
    scope: str = "SCHEMA"  # "SCHEMA" (layer/field structure) or "DOMAIN" (feature/record attribute)
    violating_fids: List[int] = field(default_factory=list)
    source_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_field_type(raw_type: str) -> str:
    """Normalize QGIS / OGR / PostGIS field type names to canonical families."""
    t = str(raw_type or "").strip().lower()
    if not t:
        return "OTHER"
    if any(k in t for k in ("int", "long", "short", "serial", "oid")):
        return "INTEGER"
    if any(k in t for k in ("real", "double", "float", "numeric", "decimal")):
        return "REAL"
    if any(k in t for k in ("str", "char", "text", "uuid", "guid")):
        return "STRING"
    if "bool" in t:
        return "BOOLEAN"
    if any(k in t for k in ("date", "time")):
        return "DATE"
    return t.upper()


def _is_null_or_empty(val: Any) -> bool:
    """Return True if a QGIS attribute value is NULL, QVariant(NULL), None, or blank string."""
    if val is None:
        return True
    # PyQt5/PyQt6 QVariant NULL check
    is_null_fn = getattr(val, "isNull", None)
    if callable(is_null_fn):
        try:
            if is_null_fn():
                return True
        except Exception as exc:
            logging.getLogger("topoaudit_plugin").debug("isNull check skipped: %s", exc)
    if isinstance(val, str):
        return val.strip() == ""
    return False


def _to_float(val: Any) -> Optional[float]:
    """Safely convert an attribute value to finite float, or None."""
    if _is_null_or_empty(val):
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def build_schema_template_from_records(
    records: List[AuditRecord],
    strict_extra_layers: bool = False,
    include_srid: bool = True,
) -> Dict[str, Any]:
    """Build a JSON-serializable schema template dict from Tab 1 AuditRecord list."""
    layers_spec: List[Dict[str, Any]] = []
    seen_layers: Set[str] = set()

    for rec in records:
        lname = rec.layer_name
        key = lname.lower()
        if key in seen_layers:
            continue
        seen_layers.add(key)

        fields_spec: List[Dict[str, Any]] = []
        for f in rec.fields_info or []:
            fname = str(f.get("name", "")).strip()
            if not fname:
                continue
            f_entry: Dict[str, Any] = {
                "name": fname,
                "type": normalize_field_type(f.get("type", "")),
                "required": True,
                "not_null": False,
            }
            if f.get("domain_values"):
                f_entry["allowed_values"] = list(f["domain_values"])
            if f.get("domain_labels"):
                f_entry["domain_labels"] = dict(f["domain_labels"])
            fields_spec.append(f_entry)

        layer_entry: Dict[str, Any] = {
            "layer_name": lname,
            "required": True,
            "geom_category": rec.geom_category,
            "fields": fields_spec,
        }
        if include_srid and rec.srid and rec.srid not in ("Undefined", "-"):
            layer_entry["expected_srid"] = rec.srid
        layers_spec.append(layer_entry)

    return {
        "schema_version": "1.0",
        "description": "TopoAudit Schema & Domain Validation Template",
        "strict_extra_layers": bool(strict_extra_layers),
        "layers": layers_spec,
    }


def save_schema_template(template: Dict[str, Any], json_path: str) -> str:
    """Save a schema template dict to a formatted JSON file."""
    os.makedirs(os.path.dirname(os.path.abspath(json_path)), exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(template, f, indent=2, ensure_ascii=False)
    return json_path


def load_schema_template(path: str) -> Dict[str, Any]:
    """
    Load a schema template from either:
    - A .json TopoAudit schema template file, OR
    - A reference spatial dataset (.gpkg, .gdb, .shp, .geojson) whose structure is audited automatically.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or "layers" not in data:
            raise ValueError("Invalid schema template JSON: missing top-level 'layers' list.")
        return data

    # Reference spatial dataset (.gpkg, .gdb, .shp, .geojson)
    sources = discover_sources(path)
    if not sources:
        raise ValueError(f"No supported spatial dataset found at: {path}")
    ref_records, _ = audit_sources(sources)
    if not ref_records:
        raise ValueError(f"Reference dataset contains no readable layers: {path}")
    return build_schema_template_from_records(ref_records, strict_extra_layers=False, include_srid=True)


def _field_has_value_rules(fspec: Dict[str, Any]) -> bool:
    """Return True if a field spec defines any feature-level value check."""
    if fspec.get("not_null"):
        return True
    allowed = fspec.get("allowed_values")
    if isinstance(allowed, list) and len(allowed) > 0:
        return True
    if fspec.get("multiple_of") is not None:
        return True
    if fspec.get("min_value") is not None or fspec.get("max_value") is not None:
        return True
    return False


def validate_schema_and_domains(
    audit_records: List[AuditRecord],
    template: Dict[str, Any],
    progress_cb: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> List[SchemaValidationIssue]:
    """
    Validate audited layers against a schema & domain template.
    Performs fast metadata-level structural checks first, followed by NoGeometry
    feature-level attribute domain/null/interval/range scans only on layers that require them.
    """
    issues: List[SchemaValidationIssue] = []
    is_cancelled = cancel_check or (lambda: False)

    layer_specs = template.get("layers", [])
    strict_extra = bool(template.get("strict_extra_layers", False))
    only_audited = bool(template.get("only_audited_layers", False))

    # Map audited records by exact name and lowercase name
    rec_by_exact: Dict[str, AuditRecord] = {}
    rec_by_lower: Dict[str, AuditRecord] = {}
    for rec in audit_records:
        rec_by_exact.setdefault(rec.layer_name, rec)
        rec_by_lower.setdefault(rec.layer_name.lower(), rec)

    expected_lower: Set[str] = set()
    # Layers that need feature-level attribute scans: (AuditRecord, List[field_spec])
    value_scan_queue: List[Tuple[AuditRecord, List[Dict[str, Any]]]] = []

    if progress_cb:
        progress_cb(5, "Checking layer & field structure...")

    # Phase 1: Structural checks
    for lspec in layer_specs:
        if is_cancelled():
            return issues

        expected_name = str(lspec.get("layer_name", "")).strip()
        if not expected_name:
            continue
        # Optional explicit pairing: compare a renamed audited layer against this template layer
        target_name = str(lspec.get("target_layer", "") or "").strip()
        lookup_name = target_name if target_name else expected_name
        expected_lower.add(lookup_name.lower())

        rec = rec_by_exact.get(lookup_name) or rec_by_lower.get(lookup_name.lower())
        required_layer = bool(lspec.get("required", True))

        if rec is None:
            if required_layer and not only_audited:
                issues.append(SchemaValidationIssue(
                    layer_name=lookup_name,
                    field_name="-",
                    check_type="MISSING_LAYER",
                    severity="CRITICAL",
                    affected_count=1,
                    sample_fids="-",
                    description=f"Required layer '{lookup_name}' is missing from the audited dataset.",
                ))
            continue

        # Geometry category check
        exp_geom = str(lspec.get("geom_category", "") or "").strip().upper()
        if exp_geom and exp_geom != "ANY" and rec.geom_category.upper() != exp_geom:
            issues.append(SchemaValidationIssue(
                layer_name=rec.layer_name,
                field_name="-",
                check_type="GEOM_MISMATCH",
                severity="CRITICAL",
                affected_count=1,
                sample_fids="-",
                description=(
                    f"Layer '{rec.layer_name}' geometry category is '{rec.geom_category}' "
                    f"(expected '{exp_geom}')."
                ),
            ))

        # Expected SRID check
        exp_srid = str(lspec.get("expected_srid", "") or "").strip().upper()
        if exp_srid and rec.srid.strip().upper() != exp_srid:
            issues.append(SchemaValidationIssue(
                layer_name=rec.layer_name,
                field_name="-",
                check_type="SRID_MISMATCH",
                severity="WARNING",
                affected_count=1,
                sample_fids="-",
                description=(
                    f"Layer '{rec.layer_name}' SRID is '{rec.srid}' (expected '{exp_srid}')."
                ),
            ))

        # Field structure checks
        actual_fields_exact: Dict[str, Dict[str, Any]] = {}
        actual_fields_lower: Dict[str, Dict[str, Any]] = {}
        for f in rec.fields_info or []:
            fn = str(f.get("name", ""))
            actual_fields_exact[fn] = f
            actual_fields_lower[fn.lower()] = f

        fields_to_scan: List[Dict[str, Any]] = []
        for fspec in lspec.get("fields", []):
            fname = str(fspec.get("name", "")).strip()
            if not fname:
                continue
            actual_f = actual_fields_exact.get(fname) or actual_fields_lower.get(fname.lower())
            if actual_f is None:
                if bool(fspec.get("required", True)):
                    issues.append(SchemaValidationIssue(
                        layer_name=rec.layer_name,
                        field_name=fname,
                        check_type="MISSING_FIELD",
                        severity="CRITICAL",
                        affected_count=1,
                        sample_fids="-",
                        description=f"Required field '{fname}' is missing in layer '{rec.layer_name}'.",
                    ))
                continue

            exp_type = str(fspec.get("type", "") or "").strip()
            if exp_type and exp_type.upper() != "ANY":
                norm_exp = normalize_field_type(exp_type)
                norm_act = normalize_field_type(actual_f.get("type", ""))
                # Allow INTEGER where REAL is expected? No, report as WARNING so user can verify.
                if norm_exp != norm_act:
                    issues.append(SchemaValidationIssue(
                        layer_name=rec.layer_name,
                        field_name=actual_f.get("name", fname),
                        check_type="TYPE_MISMATCH",
                        severity="WARNING",
                        affected_count=1,
                        sample_fids="-",
                        description=(
                            f"Field '{actual_f.get('name', fname)}' type is '{actual_f.get('type', '')}' "
                            f"({norm_act}), expected '{exp_type}' ({norm_exp})."
                        ),
                    ))

            if _field_has_value_rules(fspec):
                fspec_copy = dict(fspec)
                fspec_copy["_actual_name"] = actual_f.get("name", fname)
                fields_to_scan.append(fspec_copy)

        if fields_to_scan:
            value_scan_queue.append((rec, fields_to_scan))

    # Extra layers check
    if strict_extra:
        for rec in audit_records:
            if rec.layer_name.lower() not in expected_lower:
                issues.append(SchemaValidationIssue(
                    layer_name=rec.layer_name,
                    field_name="-",
                    check_type="EXTRA_LAYER",
                    severity="INFO",
                    affected_count=1,
                    sample_fids="-",
                    description=f"Layer '{rec.layer_name}' is not defined in the schema template.",
                ))

    if not value_scan_queue:
        if progress_cb:
            progress_cb(100, f"Schema validation complete ({len(issues)} issue(s)).")
        return issues

    # Phase 2: Fast NoGeometry attribute & domain value scans
    total_layers = len(value_scan_queue)
    for layer_idx, (rec, fspecs) in enumerate(value_scan_queue):
        if is_cancelled():
            return issues

        base_pct = 15 + int(85 * (layer_idx / max(1, total_layers)))
        if progress_cb:
            progress_cb(base_pct, f"Scanning attributes in {rec.layer_name}...")

        vlayer: Optional[QgsVectorLayer] = open_vector_layer(rec.source_path, rec.layer_name)
        if vlayer is None or not vlayer.isValid():
            issues.append(SchemaValidationIssue(
                layer_name=rec.layer_name,
                field_name="-",
                check_type="MISSING_LAYER",
                severity="WARNING",
                affected_count=1,
                sample_fids="-",
                description=f"Could not open layer '{rec.layer_name}' for attribute domain scan.",
            ))
            continue

        # Prepare per-field compiled checkers
        field_indices: List[int] = []
        checkers: List[Dict[str, Any]] = []
        for fs in fspecs:
            actual_name = fs["_actual_name"]
            idx = vlayer.fields().indexOf(actual_name)
            if idx < 0:
                continue
            field_indices.append(idx)

            allowed_raw = fs.get("allowed_values")
            case_sens = bool(fs.get("case_sensitive", False))
            allowed_set: Optional[Set[str]] = None
            if isinstance(allowed_raw, list) and len(allowed_raw) > 0:
                if case_sens:
                    allowed_set = {str(v).strip() for v in allowed_raw}
                else:
                    allowed_set = {str(v).strip().lower() for v in allowed_raw}

            mult_val = fs.get("multiple_of")
            mult_step = float(mult_val) if (mult_val is not None and float(mult_val) > 0) else None
            mult_tol = float(fs.get("multiple_tolerance", 1e-6))

            min_v = float(fs["min_value"]) if fs.get("min_value") is not None else None
            max_v = float(fs["max_value"]) if fs.get("max_value") is not None else None

            checkers.append({
                "idx": idx,
                "name": actual_name,
                "not_null": bool(fs.get("not_null", False)),
                "allowed_set": allowed_set,
                "allowed_raw": allowed_raw,
                "case_sensitive": case_sens,
                "multiple_of": mult_step,
                "multiple_tol": mult_tol,
                "min_value": min_v,
                "max_value": max_v,
                # Accumulators: count, sample_fids (max 10), sample_vals (max 5)
                "null_count": 0,
                "null_fids": [],
                "dom_count": 0,
                "dom_fids": [],
                "dom_vals": [],
                "int_count": 0,
                "int_fids": [],
                "int_vals": [],
                "rng_count": 0,
                "rng_fids": [],
                "rng_vals": [],
            })

        if not checkers:
            continue

        req = QgsFeatureRequest()
        req.setFlags(QgsFeatureRequest.Flag.NoGeometry)
        req.setSubsetOfAttributes(list(set(field_indices)))

        total_feats = max(1, int(vlayer.featureCount()))
        scanned = 0
        for feat in vlayer.getFeatures(req):
            if is_cancelled():
                return issues
            scanned += 1
            if progress_cb and (scanned % 10000 == 0 or scanned == total_feats):
                sub_pct = base_pct + int((85 / max(1, total_layers)) * min(1.0, scanned / total_feats))
                progress_cb(
                    min(99, sub_pct),
                    f"Scanning {rec.layer_name} ({scanned:,}/{total_feats:,})...",
                )

            fid_int = int(feat.id())
            for chk in checkers:
                val = feat.attribute(chk["idx"])
                is_empty = _is_null_or_empty(val)

                if is_empty:
                    if chk["not_null"]:
                        chk["null_count"] += 1
                        if len(chk["null_fids"]) < 1000:
                            chk["null_fids"].append(fid_int)
                    continue

                # Domain list check
                if chk["allowed_set"] is not None:
                    s_val = str(val).strip()
                    cmp_val = s_val if chk["case_sensitive"] else s_val.lower()
                    if cmp_val not in chk["allowed_set"]:
                        chk["dom_count"] += 1
                        if len(chk["dom_fids"]) < 1000:
                            chk["dom_fids"].append(fid_int)
                        if len(chk["dom_vals"]) < 5 and s_val not in chk["dom_vals"]:
                            chk["dom_vals"].append(s_val)

                # Numeric checks (multiple_of and min/max range)
                if chk["multiple_of"] is not None or chk["min_value"] is not None or chk["max_value"] is not None:
                    num = _to_float(val)
                    if num is None:
                        if chk["multiple_of"] is not None:
                            chk["int_count"] += 1
                            if len(chk["int_fids"]) < 1000:
                                chk["int_fids"].append(fid_int)
                            if len(chk["int_vals"]) < 5:
                                chk["int_vals"].append(str(val))
                        continue

                    if chk["multiple_of"] is not None:
                        step = chk["multiple_of"]
                        rem = abs(num % step)
                        dist_to_mult = min(rem, abs(step - rem))
                        if dist_to_mult > chk["multiple_tol"]:
                            chk["int_count"] += 1
                            if len(chk["int_fids"]) < 1000:
                                chk["int_fids"].append(fid_int)
                            s_num = f"{num:g}"
                            if len(chk["int_vals"]) < 5 and s_num not in chk["int_vals"]:
                                chk["int_vals"].append(s_num)

                    if (
                        (chk["min_value"] is not None and num < chk["min_value"])
                        or (chk["max_value"] is not None and num > chk["max_value"])
                    ):
                        chk["rng_count"] += 1
                        if len(chk["rng_fids"]) < 1000:
                            chk["rng_fids"].append(fid_int)
                        s_num = f"{num:g}"
                        if len(chk["rng_vals"]) < 5 and s_num not in chk["rng_vals"]:
                            chk["rng_vals"].append(s_num)

        # Emit aggregated issues for this layer
        for chk in checkers:
            fname = chk["name"]
            if chk["null_count"] > 0:
                issues.append(SchemaValidationIssue(
                    layer_name=rec.layer_name,
                    field_name=fname,
                    check_type="NULL_VALUE",
                    severity="CRITICAL",
                    affected_count=chk["null_count"],
                    sample_fids=", ".join(str(x) for x in chk["null_fids"][:10]),
                    description=(
                        f"Field '{fname}' has {chk['null_count']:,} NULL or empty value(s) "
                        f"in layer '{rec.layer_name}'."
                    ),
                    scope="DOMAIN",
                    violating_fids=list(chk["null_fids"]),
                ))
            if chk["dom_count"] > 0:
                samples = ", ".join(chk["dom_vals"])
                issues.append(SchemaValidationIssue(
                    layer_name=rec.layer_name,
                    field_name=fname,
                    check_type="DOMAIN_VIOLATION",
                    severity="WARNING",
                    affected_count=chk["dom_count"],
                    sample_fids=", ".join(str(x) for x in chk["dom_fids"][:10]),
                    description=(
                        f"Field '{fname}' has {chk['dom_count']:,} value(s) outside allowed domain "
                        f"(samples: {samples})."
                    ),
                    scope="DOMAIN",
                    violating_fids=list(chk["dom_fids"]),
                ))
            if chk["int_count"] > 0:
                samples = ", ".join(chk["int_vals"])
                issues.append(SchemaValidationIssue(
                    layer_name=rec.layer_name,
                    field_name=fname,
                    check_type="INTERVAL_VIOLATION",
                    severity="WARNING",
                    affected_count=chk["int_count"],
                    sample_fids=", ".join(str(x) for x in chk["int_fids"][:10]),
                    description=(
                        f"Field '{fname}' has {chk['int_count']:,} value(s) not a multiple of "
                        f"{chk['multiple_of']:g} (samples: {samples})."
                    ),
                    scope="DOMAIN",
                    violating_fids=list(chk["int_fids"]),
                ))
            if chk["rng_count"] > 0:
                samples = ", ".join(chk["rng_vals"])
                lo = f"{chk['min_value']:g}" if chk["min_value"] is not None else "-inf"
                hi = f"{chk['max_value']:g}" if chk["max_value"] is not None else "+inf"
                issues.append(SchemaValidationIssue(
                    layer_name=rec.layer_name,
                    field_name=fname,
                    check_type="RANGE_VIOLATION",
                    severity="WARNING",
                    affected_count=chk["rng_count"],
                    sample_fids=", ".join(str(x) for x in chk["rng_fids"][:10]),
                    description=(
                        f"Field '{fname}' has {chk['rng_count']:,} value(s) outside range "
                        f"[{lo}, {hi}] (samples: {samples})."
                    ),
                    scope="DOMAIN",
                    violating_fids=list(chk["rng_fids"]),
                ))

    if progress_cb:
        progress_cb(100, f"Schema & domain validation complete ({len(issues)} issue(s)).")
    return issues


def validate_schema_by_source(
    audit_records: List[AuditRecord],
    template: Dict[str, Any],
    structural_only: bool = True,
) -> List[SchemaValidationIssue]:
    """
    Validate audited records grouped by source_name (ideal for Batch Folder audits
    containing multiple .gdb / .gpkg files). When structural_only=True, only checks
    layer/field/geometry/SRID structure without scanning feature attributes.
    """
    from collections import OrderedDict

    by_source: "OrderedDict[str, List[AuditRecord]]" = OrderedDict()
    for rec in audit_records:
        by_source.setdefault(rec.source_name, []).append(rec)

    tpl_use = template
    if structural_only:
        stripped_layers = []
        for lspec in template.get("layers", []):
            lc = dict(lspec)
            lc["fields"] = [
                {k: v for k, v in f.items() if k in ("name", "type", "required")}
                for f in lspec.get("fields", [])
            ]
            stripped_layers.append(lc)
        tpl_use = dict(template)
        tpl_use["layers"] = stripped_layers

    all_issues: List[SchemaValidationIssue] = []
    for src_name, src_recs in by_source.items():
        src_issues = validate_schema_and_domains(src_recs, tpl_use)
        for iss in src_issues:
            iss.source_name = src_name
        all_issues.extend(src_issues)
    return all_issues


def export_schema_issues_csv(issues: List[SchemaValidationIssue], output_path: str) -> str:
    """Export schema & domain validation issues to UTF-8 CSV."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    headers = [
        "No", "Scope", "Layer", "Field", "Check Type", "Severity",
        "Affected Count", "Sample FIDs", "Description",
    ]
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for i, iss in enumerate(issues, start=1):
            writer.writerow([
                i,
                iss.scope,
                iss.layer_name,
                iss.field_name,
                iss.check_type,
                iss.severity,
                iss.affected_count,
                iss.sample_fids,
                iss.description,
            ])
    return output_path


def export_schema_issues_excel(issues: List[SchemaValidationIssue], output_path: str) -> str:
    """
    Export schema & domain validation issues to a styled Excel (.xlsx) workbook
    with two cleanly separated worksheets:
      1. Schema_Structure (layer/field metadata issues)
      2. Attribute_Domain (feature/record attribute & domain issues with Sample FIDs)
    """
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb = openpyxl.Workbook()

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    sev_fills = {
        "CRITICAL": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "WARNING": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
        "INFO": PatternFill(start_color="E0F2FE", end_color="E0F2FE", fill_type="solid"),
    }

    schema_issues = [iss for iss in issues if iss.scope != "DOMAIN"]
    domain_issues = [iss for iss in issues if iss.scope == "DOMAIN"]

    def _write_sheet(ws, title: str, rows: List[SchemaValidationIssue], include_fids: bool):
        ws.title = title
        if include_fids:
            headers = ["No", "Layer", "Field", "Check Type", "Severity", "Affected Records", "Sample FIDs", "Description"]
            widths = [6, 24, 20, 20, 12, 16, 28, 58]
        else:
            headers = ["No", "Layer", "Field", "Check Type", "Severity", "Description"]
            widths = [6, 24, 20, 20, 12, 64]

        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        for i, iss in enumerate(rows, start=1):
            if include_fids:
                ws.append([
                    i, iss.layer_name, iss.field_name, iss.check_type,
                    iss.severity, iss.affected_count, iss.sample_fids, iss.description,
                ])
            else:
                ws.append([
                    i, iss.layer_name, iss.field_name, iss.check_type,
                    iss.severity, iss.description,
                ])
            fill = sev_fills.get(iss.severity)
            if fill:
                ws.cell(row=i + 1, column=5).fill = fill

        for idx, w in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
        ws.freeze_panes = "A2"

    _write_sheet(wb.active, "Schema_Structure", schema_issues, include_fids=False)
    ws_dom = wb.create_sheet("Attribute_Domain")
    _write_sheet(ws_dom, "Attribute_Domain", domain_issues, include_fids=True)

    wb.save(output_path)
    return output_path
