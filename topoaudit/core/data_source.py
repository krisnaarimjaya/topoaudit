"""
core/data_source.py
Unified multi-format spatial data source discovery & layer loader for TopoAudit.
Supports:
- Active QGIS Project vector layers (PostGIS, GPKG, GDB, SHP, GeoJSON, Memory, WFS, etc.)
- Single file / File Geodatabase (.gdb, .gpkg, .shp, .geojson)
- Batch folder scanning with fast .gdb directory pruning
"""

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from qgis.core import (
    QgsMapLayer,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)

SUPPORTED_EXTENSIONS = {
    ".gdb": "GDB",
    ".gpkg": "GPKG",
    ".shp": "SHP",
    ".geojson": "GeoJSON",
    ".json": "GeoJSON",
}

QGIS_PROJECT_SOURCE_ID = "__QGIS_PROJECT__"


@dataclass
class DataSourceItem:
    """Represents a discoverable spatial container (file, .gdb folder, or QGIS project)."""
    source_name: str
    source_path: str
    source_format: str  # GDB, GPKG, SHP, GeoJSON, QGIS_PROJECT


def classify_wkb_type(wkb_type: int) -> Tuple[str, str, str]:
    """
    Classify a QgsWkbTypes integer into (geom_type_name, geom_category, dimension).
    geom_category is one of: POLYGON, LINE, POINT, TABLE, UNKNOWN.
    """
    if wkb_type in (QgsWkbTypes.Type.NoGeometry, QgsWkbTypes.Type.Unknown):
        if wkb_type == QgsWkbTypes.Type.NoGeometry:
            return "Table (NoGeom)", "TABLE", "Non-Spatial"
        return "Unknown", "UNKNOWN", "2D"

    gtype = QgsWkbTypes.geometryType(wkb_type)
    display_name = QgsWkbTypes.displayString(wkb_type) or "Unknown"

    has_z = QgsWkbTypes.hasZ(wkb_type)
    has_m = QgsWkbTypes.hasM(wkb_type)
    if has_z and has_m:
        dim = "3D (ZM)"
    elif has_z:
        dim = "3D (Z)"
    elif has_m:
        dim = "2D (M)"
    else:
        dim = "2D"

    if gtype == QgsWkbTypes.GeometryType.PolygonGeometry:
        return display_name, "POLYGON", dim
    if gtype == QgsWkbTypes.GeometryType.LineGeometry:
        return display_name, "LINE", dim
    if gtype == QgsWkbTypes.GeometryType.PointGeometry:
        return display_name, "POINT", dim
    if gtype == QgsWkbTypes.GeometryType.NullGeometry:
        return "Table (NoGeom)", "TABLE", "Non-Spatial"
    return display_name, "UNKNOWN", dim


def detect_source_format(path: str) -> Optional[str]:
    """Return canonical format name for a file or .gdb directory, or None if unsupported."""
    lower = path.lower().rstrip("\\/")
    for ext, fmt in SUPPORTED_EXTENSIONS.items():
        if lower.endswith(ext):
            return fmt
    return None


def discover_sources(target_path: str, batch_mode: bool = False) -> List[DataSourceItem]:
    """
    Discover spatial data sources from a single path or recursively across a folder.
    Prunes .gdb directories during os.walk so internal GDB tables are never traversed.
    """
    sources: List[DataSourceItem] = []
    if not target_path or not os.path.exists(target_path):
        return sources

    norm_path = os.path.normpath(target_path)

    if not batch_mode:
        fmt = detect_source_format(norm_path)
        if fmt:
            sources.append(DataSourceItem(os.path.basename(norm_path), norm_path, fmt))
        return sources

    # Batch folder scan
    if os.path.isfile(norm_path):
        fmt = detect_source_format(norm_path)
        if fmt:
            sources.append(DataSourceItem(os.path.basename(norm_path), norm_path, fmt))
        return sources

    # If the root itself is a .gdb folder
    if norm_path.lower().endswith(".gdb"):
        sources.append(DataSourceItem(os.path.basename(norm_path), norm_path, "GDB"))
        return sources

    for root, dirs, files in os.walk(norm_path):
        # Collect .gdb folders and prune them from further traversal
        gdb_dirs = [d for d in dirs if d.lower().endswith(".gdb")]
        for gd in sorted(gdb_dirs):
            full_gd = os.path.join(root, gd)
            sources.append(DataSourceItem(gd, full_gd, "GDB"))
        dirs[:] = [d for d in dirs if not d.lower().endswith(".gdb") and not d.startswith(".")]

        for fn in sorted(files):
            lower = fn.lower()
            if lower.endswith(".gpkg"):
                sources.append(DataSourceItem(fn, os.path.join(root, fn), "GPKG"))
            elif lower.endswith(".shp"):
                sources.append(DataSourceItem(fn, os.path.join(root, fn), "SHP"))
            elif lower.endswith(".geojson"):
                sources.append(DataSourceItem(fn, os.path.join(root, fn), "GeoJSON"))

    return sources


def get_active_qgis_vector_layers() -> List[QgsVectorLayer]:
    """Return all valid vector layers currently loaded in the active QGIS project."""
    layers: List[QgsVectorLayer] = []
    project = QgsProject.instance()
    if not project:
        return layers
    for lyr in project.mapLayers().values():
        if isinstance(lyr, QgsVectorLayer) and lyr.type() == QgsMapLayer.LayerType.VectorLayer and lyr.isValid():
            # Skip TopoAudit's own generated error preview layers
            if lyr.customProperty("topoaudit_error_layer"):
                continue
            layers.append(lyr)
    return layers


def open_vector_layer(
    source_path: str,
    layer_name: str,
    source_format: str = "",
) -> Optional[QgsVectorLayer]:
    """
    Open a QgsVectorLayer from either:
    - Active QGIS Project (source_path == QGIS_PROJECT_SOURCE_ID)
    - Multi-layer container (.gdb, .gpkg) via '|layername='
    - Single-layer file (.shp, .geojson)
    """
    if source_path == QGIS_PROJECT_SOURCE_ID:
        for lyr in get_active_qgis_vector_layers():
            if lyr.name() == layer_name:
                return lyr
        return None

    fmt = source_format or detect_source_format(source_path) or ""
    if fmt in ("GDB", "GPKG"):
        uri = f"{source_path}|layername={layer_name}"
    else:
        uri = source_path

    lyr = QgsVectorLayer(uri, layer_name, "ogr")
    return lyr if lyr.isValid() else None
