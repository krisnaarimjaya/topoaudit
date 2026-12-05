"""
exporters/spatial_exporter.py
Exports TopologyErrors to GeoPackage (.gpkg) separated into clean geometry layers:
- Error_Point (Point)
- Error_Line (LineString)
- Error_Polygon (Polygon)
Preserves the original layer CRS (fixes the legacy EPSG:4326 overwrite bug).
"""

import os
from typing import Dict, List, Tuple

from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

from ..core.models import TopologyError

ERROR_FIELDS = [
    ("source_name", QVariant.String),
    ("layer_name", QVariant.String),
    ("rule_type", QVariant.String),
    ("severity", QVariant.String),
    ("fid_a", QVariant.String),
    ("fid_b", QVariant.String),
    ("ref_layer", QVariant.String),
    ("description", QVariant.String),
]

GEOM_LAYER_SPECS = [
    ("Point", "Error_Point", "Point"),
    ("LineString", "Error_Line", "LineString"),
    ("Polygon", "Error_Polygon", "Polygon"),
]


def _resolve_crs(errors: List[TopologyError]) -> QgsCoordinateReferenceSystem:
    """Resolve the CRS from the first error that carries a valid crs_auth_id."""
    for err in errors:
        if err.crs_auth_id:
            crs = QgsCoordinateReferenceSystem()
            if err.crs_auth_id.startswith(("EPSG:", "ESRI:", "OGC:", "IAU")):
                crs = QgsCoordinateReferenceSystem(err.crs_auth_id)
            else:
                crs.createFromWkt(err.crs_auth_id)
            if crs.isValid():
                return crs
    return QgsCoordinateReferenceSystem("EPSG:4326")


def build_memory_error_layers(
    errors: List[TopologyError],
) -> List[Tuple[str, QgsVectorLayer]]:
    """
    Create in-memory QgsVectorLayers separated by geometry type (Point, Line, Polygon)
    in the original layer CRS. Used by both GeoPackage export and QGIS Map Canvas preview.
    """
    grouped: Dict[str, List[TopologyError]] = {"Point": [], "LineString": [], "Polygon": []}
    for err in errors:
        key = err.geom_type if err.geom_type in grouped else "Point"
        grouped[key].append(err)

    crs = _resolve_crs(errors)
    crs_uri = crs.authid() if crs.authid() else ""

    created: List[Tuple[str, QgsVectorLayer]] = []
    for geom_key, layer_title, mem_geom_type in GEOM_LAYER_SPECS:
        bucket = grouped[geom_key]
        if not bucket:
            continue

        uri = f"{mem_geom_type}?crs={crs_uri}" if crs_uri else mem_geom_type
        mem_layer = QgsVectorLayer(uri, layer_title, "memory")
        if not crs_uri and crs.isValid():
            mem_layer.setCrs(crs)

        prov = mem_layer.dataProvider()
        prov.addAttributes([QgsField(name, qtype) for name, qtype in ERROR_FIELDS])
        mem_layer.updateFields()

        feats: List[QgsFeature] = []
        fields = mem_layer.fields()
        for err in bucket:
            feat = QgsFeature(fields)
            feat.setAttributes([
                err.source_name,
                err.layer_name,
                err.rule_type,
                err.severity,
                str(err.feature_id),
                str(err.ref_feature_id) if err.ref_feature_id is not None else "",
                err.ref_layer_name or "",
                err.description,
            ])

            geom = None
            if err.geometry_wkt:
                geom = QgsGeometry.fromWkt(err.geometry_wkt)
            if (not geom or geom.isEmpty()) and err.coord_x is not None and err.coord_y is not None:
                geom = QgsGeometry.fromPointXY(QgsPointXY(err.coord_x, err.coord_y))

            if geom and not geom.isEmpty():
                feat.setGeometry(geom)
                feats.append(feat)

        if feats:
            prov.addFeatures(feats)
            mem_layer.updateExtents()
            mem_layer.setCustomProperty("topoaudit_error_layer", True)
            created.append((geom_key, mem_layer))

    return created


def export_errors_to_geopackage(errors: List[TopologyError], output_gpkg_path: str) -> Tuple[bool, str]:
    """
    Export TopologyErrors to a GeoPackage with separated Error_Point, Error_Line, Error_Polygon layers
    and preserved original CRS. Returns (success, message).
    """
    if not errors:
        return False, "No topology errors to export."

    if os.path.exists(output_gpkg_path):
        try:
            os.remove(output_gpkg_path)
        except Exception as exc:
            return False, f"Cannot overwrite existing file: {exc}"

    mem_layers = build_memory_error_layers(errors)
    if not mem_layers:
        return False, "No valid error geometries found."

    ctx = QgsProject.instance().transformContext()
    written_names: List[str] = []

    for idx, (_, mem_layer) in enumerate(mem_layers):
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = mem_layer.name()
        opts.actionOnExistingFile = (
            QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
            if idx == 0
            else QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
        )

        err_code, err_msg, _, _ = QgsVectorFileWriter.writeAsVectorFormatV3(
            mem_layer, output_gpkg_path, ctx, opts
        )
        if err_code != QgsVectorFileWriter.WriterError.NoError:
            return False, f"Failed writing layer '{mem_layer.name()}': {err_msg}"
        written_names.append(f"{mem_layer.name()} ({mem_layer.featureCount()})")

    return True, f"Saved layers: {', '.join(written_names)}"
