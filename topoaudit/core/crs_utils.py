"""
core/crs_utils.py
PyQGIS Native CRS management & on-the-fly metric (UTM) transformation.
Preserves the original CRS for all output error geometries.
"""

from typing import Optional, Tuple
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsUnitTypes,
    QgsVectorLayer,
)


class MetricTransformContext:
    """
    Holds forward (original -> metric) and reverse (metric -> original) transforms.
    If the source layer is already in a projected (metric) CRS, transforms are None
    and operations run directly in the native CRS with zero reprojection overhead.
    """

    def __init__(
        self,
        source_crs: QgsCoordinateReferenceSystem,
        metric_crs: QgsCoordinateReferenceSystem,
        to_metric: Optional[QgsCoordinateTransform] = None,
        to_original: Optional[QgsCoordinateTransform] = None,
    ):
        self.source_crs = source_crs
        self.metric_crs = metric_crs
        self.to_metric = to_metric
        self.to_original = to_original

    @property
    def is_transformed(self) -> bool:
        return self.to_metric is not None

    @property
    def crs_auth_id(self) -> str:
        if self.source_crs and self.source_crs.isValid():
            auth = self.source_crs.authid()
            return auth if auth else self.source_crs.toWkt()
        return ""

    def forward(self, geom: QgsGeometry) -> QgsGeometry:
        """Return a safe 2D clone of geom in metric CRS (strips Z/M before PROJ transform)."""
        if not geom or geom.isNull() or geom.isEmpty():
            return QgsGeometry()
        const_g = geom.constGet()
        if const_g is None:
            return QgsGeometry()
        clone = const_g.clone()
        if clone is None:
            return QgsGeometry()
        clone.dropZValue()
        clone.dropMValue()
        g = QgsGeometry(clone)
        if self.to_metric is not None and not g.isEmpty():
            g.transform(self.to_metric)
        return g

    def reverse(self, geom: QgsGeometry) -> QgsGeometry:
        """Return a clone of geom transformed back to original layer CRS."""
        g = QgsGeometry(geom)
        if self.to_original is not None and not g.isEmpty():
            g.transform(self.to_original)
        return g


def get_utm_epsg_from_extent(extent: QgsRectangle) -> int:
    """Calculate the WGS 84 UTM EPSG code from a geographic bounding box."""
    if extent.isNull() or extent.isEmpty():
        return 32748  # Safe fallback (UTM 48S)

    cx = max(-180.0, min(180.0, (extent.xMinimum() + extent.xMaximum()) / 2.0))
    cy = (extent.yMinimum() + extent.yMaximum()) / 2.0
    zone = max(1, min(60, int((cx + 180.0) / 6.0) + 1))
    base = 32700 if cy < 0 else 32600
    return base + zone


def build_metric_context(layer: QgsVectorLayer) -> MetricTransformContext:
    """
    Build a MetricTransformContext for a QgsVectorLayer.
    - If CRS is projected (metric), no transformation is created.
    - If CRS is geographic (degrees), creates on-the-fly transforms to local UTM.
    """
    src_crs = layer.crs()
    if not src_crs or not src_crs.isValid():
        return MetricTransformContext(src_crs, src_crs, None, None)

    # Handle both standard geographic CRS and custom/compound ESRI geographic CRS (e.g. GCS_SRGI2013)
    is_geo = src_crs.isGeographic() or src_crs.mapUnits() == QgsUnitTypes.DistanceUnit.DistanceDegrees
    if not is_geo:
        return MetricTransformContext(src_crs, src_crs, None, None)

    utm_epsg = get_utm_epsg_from_extent(layer.extent())
    metric_crs = QgsCoordinateReferenceSystem(f"EPSG:{utm_epsg}")
    ctx = QgsProject.instance().transformContext()

    to_metric = QgsCoordinateTransform(src_crs, metric_crs, ctx)
    to_original = QgsCoordinateTransform(metric_crs, src_crs, ctx)
    if not to_metric.isValid():
        # Safe fallback for custom compound GCS without direct PROJ datum shift
        fallback_geo = QgsCoordinateReferenceSystem("EPSG:4326")
        to_metric = QgsCoordinateTransform(fallback_geo, metric_crs, ctx)
        to_original = QgsCoordinateTransform(metric_crs, fallback_geo, ctx)
    return MetricTransformContext(src_crs, metric_crs, to_metric, to_original)


def build_layer_to_crs_transform(
    src_crs: QgsCoordinateReferenceSystem,
    dst_crs: QgsCoordinateReferenceSystem,
) -> Optional[QgsCoordinateTransform]:
    """Return a transform from src_crs to dst_crs if they differ and both are valid."""
    if not src_crs or not dst_crs or not src_crs.isValid() or not dst_crs.isValid():
        return None
    if src_crs == dst_crs:
        return None
    return QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance().transformContext())
