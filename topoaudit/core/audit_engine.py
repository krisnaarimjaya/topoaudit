"""
core/audit_engine.py
Multi-format spatial structure & metadata audit engine for TopoAudit.
Works on Active QGIS Project layers as well as File/Folder sources (.gdb, .gpkg, .shp, .geojson).
"""

import html
import logging
import os
import re
from typing import Callable, Dict, List, Optional, Tuple

from qgis.core import QgsVectorLayer, QgsWkbTypes

from .data_source import (
    QGIS_PROJECT_SOURCE_ID,
    DataSourceItem,
    classify_wkb_type,
    get_active_qgis_vector_layers,
    open_vector_layer,
)
from .models import AuditRecord

try:
    from osgeo import ogr, osr, gdal  # type: ignore
    ogr.UseExceptions()
    gdal.PushErrorHandler("CPLQuietErrorHandler")
    HAS_OGR = True
except ImportError:
    HAS_OGR = False


def _read_gdb_metadata_maps(gdb_path: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    Read Feature Dataset membership and fallback WKT CRS from GDB_Items (OpenFileGDB).
    Avoids WHERE clause to prevent .atx index driver issues.
    """
    dataset_map: Dict[str, str] = {}
    fallback_wkt_map: Dict[str, str] = {}
    if not HAS_OGR:
        return dataset_map, fallback_wkt_map

    ds = None
    try:
        ds = ogr.Open(gdb_path, 0)
        if not ds:
            return dataset_map, fallback_wkt_map
        sql = ds.ExecuteSQL("SELECT Name, Path, Type, Definition FROM GDB_Items")
        if sql:
            for feat in sql:
                f_type = (feat.GetField("Type") or "").lower()
                f_name = feat.GetField("Name")
                f_path = feat.GetField("Path")
                f_defn = feat.GetField("Definition")

                # FeatureClass GUID: {70737809-852C-4A03-9E22-2CECEA5B9BFA}
                if "{70737809-852c-4a03-9e22-2cecea5b9bfa}" in f_type and f_name:
                    if f_path:
                        parts = [p for p in f_path.strip("\\").split("\\") if p]
                        dataset_map[f_name] = parts[0] if len(parts) > 1 else "-"

                if f_defn and f_name and "<SpatialReference" in f_defn:
                    wkt_match = re.search(r"<WKT>(.*?)</WKT>", f_defn, re.DOTALL)
                    if wkt_match and wkt_match.group(1):
                        fallback_wkt_map[f_name] = html.unescape(wkt_match.group(1).strip())
            ds.ReleaseResultSet(sql)
    except Exception as exc:
        logging.getLogger("topoaudit_plugin").debug("GDB_Items metadata lookup skipped: %s", exc)
    finally:
        ds = None

    return dataset_map, fallback_wkt_map


def _parse_fallback_wkt(wkt: str) -> Tuple[str, str]:
    """Extract (srid, crs_name) from ESRI Compound CRS WKT when PROJ fails."""
    srid = "Undefined"
    crs_name = "Undefined"
    if not HAS_OGR or not wkt:
        return srid, crs_name

    horiz_wkt = re.split(r",VERTCS\[", wkt)[0]
    temp_srs = osr.SpatialReference()
    if temp_srs.ImportFromWkt(horiz_wkt) == 0:
        auth_name = temp_srs.GetAuthorityName(None) or "EPSG"
        auth_code = temp_srs.GetAuthorityCode(None) or temp_srs.GetAttrValue("AUTHORITY", 1)
        if auth_code:
            srid = f"{auth_name}:{auth_code}"
        crs_name = temp_srs.GetName() or "Unknown CRS"
    else:
        epsg_m = re.findall(r'AUTHORITY\["(EPSG|ESRI)",\s*"?(\d+)"?\]', wkt)
        name_m = re.findall(r'(?:GEOGCS|PROJCS)\["([^"]+)"', wkt)
        if epsg_m:
            srid = f"{epsg_m[0][0]}:{epsg_m[0][1]}"
        if name_m:
            crs_name = name_m[0]

    vert_match = re.search(r'VERTCS\["([^"]+)"', wkt)
    if vert_match and crs_name != "Undefined":
        crs_name += f" + {vert_match.group(1)} (3D Compound)"

    return srid, crs_name


def _list_sublayers(source: DataSourceItem) -> List[str]:
    """List vector layer names inside a file/container using GDAL/OGR."""
    if source.source_format in ("SHP", "GeoJSON"):
        return [os.path.splitext(os.path.basename(source.source_path))[0]]

    if not HAS_OGR:
        return []

    layer_names: List[str] = []
    ds = None
    try:
        ds = ogr.Open(source.source_path, 0)
        if ds:
            for i in range(ds.GetLayerCount()):
                lyr = ds.GetLayerByIndex(i)
                if not lyr:
                    continue
                lname = lyr.GetName()
                # Skip internal ESRI system tables & topology dirty/error layers only if system GDB_
                if lname.lower().startswith("gdb_"):
                    continue
                layer_names.append(lname)
    except Exception as exc:
        logging.getLogger("topoaudit_plugin").debug("Sublayer listing failed for %s: %s", source.source_path, exc)
    finally:
        ds = None

    return layer_names


def inspect_qgs_layer(
    layer: QgsVectorLayer,
    source_name: str,
    source_path: str,
    source_format: str,
    feature_dataset: str = "-",
    fallback_wkt: Optional[str] = None,
) -> AuditRecord:
    """Inspect a single QgsVectorLayer and produce an AuditRecord."""
    wkb_type = layer.wkbType()
    geom_type, geom_cat, dim_str = classify_wkb_type(wkb_type)

    # CRS / SRID
    crs = layer.crs()
    if crs and crs.isValid():
        auth = crs.authid()
        srid = auth if auth else "Custom"
        crs_name = crs.description() or "Unknown CRS"
    elif fallback_wkt:
        srid, crs_name = _parse_fallback_wkt(fallback_wkt)
    else:
        srid = "Undefined"
        crs_name = "Undefined"

    # Feature count
    count = layer.featureCount()
    if count < 0:
        count = sum(1 for _ in layer.getFeatures())

    # Fields, Primary Key & GlobalID
    fields_info = []
    has_globalid = False
    pk_attrs = layer.primaryKeyAttributes()
    fields = layer.fields()
    if pk_attrs and 0 <= pk_attrs[0] < fields.count():
        pk_name = fields.field(pk_attrs[0]).name()
    else:
        pk_name = "FID"

    QGIS_NULL_SENTINEL = "{2839923C-8B7D-419E-B84B-CA2FE9B80EC7}"

    for f_idx, f in enumerate(fields):
        fname = f.name()
        f_entry = {
            "name": fname,
            "type": f.typeName(),
            "width": f.length(),
            "precision": f.precision(),
        }
        # Auto-detect QGIS ValueMap / FileGDB / GeoPackage coded-value domain
        try:
            ws = layer.editorWidgetSetup(f_idx)
            if ws and ws.type() == "ValueMap":
                raw_map = (ws.config() or {}).get("map")
                dom_vals: List[str] = []
                dom_labels: Dict[str, str] = {}
                entries = []
                if isinstance(raw_map, list):
                    for item in raw_map:
                        if isinstance(item, dict):
                            entries.extend(item.items())
                elif isinstance(raw_map, dict):
                    entries.extend(raw_map.items())
                for desc_k, code_v in entries:
                    if code_v is None:
                        continue
                    s_code = str(code_v).strip()
                    if not s_code or s_code == QGIS_NULL_SENTINEL:
                        continue
                    if s_code not in dom_labels:
                        dom_vals.append(s_code)
                        dom_labels[s_code] = str(desc_k).strip()
                if dom_vals:
                    f_entry["domain_values"] = dom_vals
                    f_entry["domain_labels"] = dom_labels
        except Exception as exc:
            logging.getLogger("topoaudit_plugin").debug("ValueMap domain lookup skipped for %s: %s", fname, exc)

        fields_info.append(f_entry)
        upper = fname.upper()
        if "GLOBALID" in upper or "GLOBAL_ID" in upper:
            has_globalid = True

    # QC flags
    qc_flags = []
    if count == 0:
        qc_flags.append("EMPTY (0)")
    if srid == "Undefined" and geom_cat != "TABLE":
        qc_flags.append("NO SRID")
    qc_status = "OK" if not qc_flags else " | ".join(qc_flags)

    return AuditRecord(
        source_name=source_name,
        source_path=source_path,
        source_format=source_format,
        feature_dataset=feature_dataset,
        layer_name=layer.name(),
        geom_type=geom_type,
        geom_category=geom_cat,
        dimension=dim_str,
        srid=srid,
        crs_name=crs_name,
        record_count=count,
        primary_key=pk_name,
        global_id="YES" if has_globalid else "NO",
        field_count=len(fields_info),
        fields_info=fields_info,
        qc_status=qc_status,
    )


def audit_sources(
    sources: List[DataSourceItem],
    on_record: Optional[Callable[[AuditRecord], None]] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[List[AuditRecord], Dict[str, int]]:
    """
    Audit one or more DataSourceItems (files/GDBs or QGIS_PROJECT) and return (records, stats).
    """
    is_cancelled = cancel_check or (lambda: False)
    records: List[AuditRecord] = []
    stats = {
        "total_sources": len(sources),
        "total_layers": 0,
        "total_features": 0,
        "empty_layers": 0,
        "undefined_srid": 0,
        "total_tables": 0,
    }

    total_src = max(1, len(sources))

    for s_idx, src in enumerate(sources):
        if is_cancelled():
            break

        if src.source_format == "QGIS_PROJECT":
            qgs_layers = get_active_qgis_vector_layers()
            total_l = max(1, len(qgs_layers))
            for l_idx, lyr in enumerate(qgs_layers):
                if is_cancelled():
                    break
                if on_progress:
                    on_progress(l_idx + 1, total_l, f"Auditing QGIS Layer: {lyr.name()}")
                provider = lyr.providerType().upper()
                rec = inspect_qgs_layer(
                    layer=lyr,
                    source_name="Active QGIS Project",
                    source_path=QGIS_PROJECT_SOURCE_ID,
                    source_format=f"QGIS ({provider})",
                )
                _accumulate(records, stats, rec, on_record)
            continue

        if on_progress:
            on_progress(s_idx + 1, total_src, f"Opening [{s_idx + 1}/{total_src}]: {src.source_name}")

        dataset_map: Dict[str, str] = {}
        fallback_wkt_map: Dict[str, str] = {}
        if src.source_format == "GDB":
            dataset_map, fallback_wkt_map = _read_gdb_metadata_maps(src.source_path)

        sublayers = _list_sublayers(src)
        for lname in sublayers:
            if is_cancelled():
                break
            if on_progress:
                on_progress(s_idx + 1, total_src, f"Auditing {src.source_name} -> {lname}")
            lyr = open_vector_layer(src.source_path, lname, src.source_format)
            if not lyr:
                continue
            rec = inspect_qgs_layer(
                layer=lyr,
                source_name=src.source_name,
                source_path=src.source_path,
                source_format=src.source_format,
                feature_dataset=dataset_map.get(lname, "-"),
                fallback_wkt=fallback_wkt_map.get(lname),
            )
            _accumulate(records, stats, rec, on_record)

    return records, stats


def _accumulate(
    records: List[AuditRecord],
    stats: Dict[str, int],
    rec: AuditRecord,
    on_record: Optional[Callable[[AuditRecord], None]],
) -> None:
    records.append(rec)
    stats["total_layers"] += 1
    stats["total_features"] += rec.record_count
    if rec.record_count == 0:
        stats["empty_layers"] += 1
    if rec.srid == "Undefined" and rec.geom_category != "TABLE":
        stats["undefined_srid"] += 1
    if rec.geom_category == "TABLE":
        stats["total_tables"] += 1
    if on_record:
        on_record(rec)
