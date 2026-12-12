"""
core/crs_utils.py
PyQGIS Native CRS management & on-the-fly metric (UTM) transformation.
Preserves the original CRS for all output error geometries.
"""

from typing import List, Optional, Tuple
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsUnitTypes,
    QgsVectorLayer,
)


MEASUREMENT_CRS_PRESETS: List[Tuple[str, str]] = [
    ("ELLIPSOIDAL", "ELLIPSOIDAL — Geodesic (WGS84/GRS80, Default)"),
    ("AUTO_UTM", "AUTO_UTM — Automatic Local UTM Zone"),
    ("LAYER_CRS", "LAYER_CRS — Native Layer CRS (Planar)"),
    ("ESRI:54034", "ESRI:54034 — World Cylindrical Equal Area"),
    ("ESRI:54002", "ESRI:54002 — World Equidistant Cylindrical"),
    ("EPSG:6933", "EPSG:6933 — WGS 84 Global Equal Area (EASE-Grid 2.0)"),
    ("EPSG:3035", "EPSG:3035 — ETRS89 / LAEA Europe (INSPIRE)"),
    ("EPSG:5070", "EPSG:5070 — NAD83 / Conus Albers (USGS)"),
]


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
    ext = layer.extent()

    if not src_crs or not src_crs.isValid():
        # Handle Undefined / EPSG:0 layers whose coordinates are clearly geographic lon/lat degrees
        # (prevents metric tolerances like 12.5 m from being interpreted as 12.5 degrees ~ 1,388 km!)
        looks_geographic = (
            not ext.isNull()
            and not ext.isEmpty()
            and -180.0 <= ext.xMinimum() <= 180.0
            and -180.0 <= ext.xMaximum() <= 180.0
            and -90.0 <= ext.yMinimum() <= 90.0
            and -90.0 <= ext.yMaximum() <= 90.0
        )
        if not looks_geographic:
            return MetricTransformContext(src_crs, src_crs, None, None)
        src_crs = QgsCoordinateReferenceSystem("EPSG:4326")

    # Handle both standard geographic CRS and custom/compound ESRI geographic CRS (e.g. GCS_SRGI2013)
    is_geo = src_crs.isGeographic() or src_crs.mapUnits() == QgsUnitTypes.DistanceUnit.DistanceDegrees
    if not is_geo:
        return MetricTransformContext(src_crs, src_crs, None, None)

    utm_epsg = get_utm_epsg_from_extent(ext)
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


class GeometryMeasurer:
    """
    Flexible area & length measurer supporting:
    - 'ELLIPSOIDAL': Geodesic measurement via QgsDistanceArea (WGS84/GRS80 ellipsoid)
    - 'AUTO_UTM': Automatic local UTM zone planar measurement
    - 'LAYER_CRS': Native layer CRS planar measurement
    - Any custom projected CRS code (e.g. 'ESRI:54034', 'ESRI:54002', 'EPSG:3035', 'EPSG:5070', 'EPSG:32750')
    """

    def __init__(
        self,
        label: str,
        distance_area: Optional[QgsDistanceArea] = None,
        metric_ctx: Optional[MetricTransformContext] = None,
        planar_only: bool = False,
    ):
        self.label = label
        self._da = distance_area
        self._ctx = metric_ctx
        self._planar_only = planar_only

    @staticmethod
    def _clean_2d(geom: QgsGeometry) -> QgsGeometry:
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
        return QgsGeometry(clone)

    def measure_length(self, geom: QgsGeometry) -> float:
        g = self._clean_2d(geom)
        if g.isEmpty():
            return 0.0
        if self._da is not None:
            return float(self._da.measureLength(g))
        if self._ctx is not None:
            gm = self._ctx.forward(g)
            return float(gm.length()) if not gm.isEmpty() else 0.0
        return float(g.length())

    def measure_area(self, geom: QgsGeometry) -> float:
        g = self._clean_2d(geom)
        if g.isEmpty():
            return 0.0
        if self._da is not None:
            return float(self._da.measureArea(g))
        if self._ctx is not None:
            gm = self._ctx.forward(g)
            return float(gm.area()) if not gm.isEmpty() else 0.0
        return float(g.area())


def _resolve_effective_source_crs(layer: QgsVectorLayer) -> QgsCoordinateReferenceSystem:
    """Return layer CRS, falling back to EPSG:4326 if Undefined with lon/lat extent."""
    src_crs = layer.crs()
    if src_crs and src_crs.isValid():
        return src_crs
    ext = layer.extent()
    if (
        not ext.isNull()
        and not ext.isEmpty()
        and -180.0 <= ext.xMinimum() <= 180.0
        and -180.0 <= ext.xMaximum() <= 180.0
        and -90.0 <= ext.yMinimum() <= 90.0
        and -90.0 <= ext.yMaximum() <= 90.0
    ):
        return QgsCoordinateReferenceSystem("EPSG:4326")
    return src_crs


def build_geometry_measurer(layer: QgsVectorLayer, measurement_crs: str = "ELLIPSOIDAL") -> GeometryMeasurer:
    """Build a GeometryMeasurer according to the chosen Measurement CRS standard."""
    raw = (measurement_crs or "ELLIPSOIDAL").strip()
    # Allow display label format 'ESRI:54034 — World Cylindrical Equal Area'
    code = raw.split("—")[0].split(" - ")[0].strip() if raw else "ELLIPSOIDAL"
    code_upper = code.upper()

    if code_upper == "LAYER_CRS":
        src = layer.crs()
        lbl = src.authid() if (src and src.isValid() and src.authid()) else "Layer CRS"
        return GeometryMeasurer(label=f"{lbl} Planar", planar_only=True)

    if code_upper == "AUTO_UTM":
        mctx = build_metric_context(layer)
        lbl = mctx.metric_crs.authid() if (mctx.metric_crs and mctx.metric_crs.isValid()) else "Auto UTM"
        return GeometryMeasurer(label=lbl, metric_ctx=mctx)

    if code_upper == "ELLIPSOIDAL" or not code:
        src_crs = _resolve_effective_source_crs(layer)
        da = QgsDistanceArea()
        tctx = QgsProject.instance().transformContext()
        if src_crs and src_crs.isValid():
            da.setSourceCrs(src_crs, tctx)
            ell = src_crs.ellipsoidAcronym() or "WGS84"
            da.setEllipsoid(ell)
        else:
            da.setEllipsoid("WGS84")
        return GeometryMeasurer(label="Ellipsoidal", distance_area=da)

    # Custom projected CRS (e.g. ESRI:54034, ESRI:54002, EPSG:6933, EPSG:3035, EPSG:5070, EPSG:32750)
    target_crs = QgsCoordinateReferenceSystem(code)
    if not target_crs.isValid():
        # Graceful fallback to Ellipsoidal if user typed an unrecognized code
        return build_geometry_measurer(layer, "ELLIPSOIDAL")

    src_crs = _resolve_effective_source_crs(layer)
    tctx = QgsProject.instance().transformContext()
    if src_crs and src_crs.isValid() and src_crs == target_crs:
        return GeometryMeasurer(label=target_crs.authid() or code, planar_only=True)

    to_target = QgsCoordinateTransform(src_crs, target_crs, tctx) if (src_crs and src_crs.isValid()) else None
    to_orig = QgsCoordinateTransform(target_crs, src_crs, tctx) if (src_crs and src_crs.isValid()) else None
    if to_target is None or not to_target.isValid():
        fallback_geo = QgsCoordinateReferenceSystem("EPSG:4326")
        to_target = QgsCoordinateTransform(fallback_geo, target_crs, tctx)
        to_orig = QgsCoordinateTransform(target_crs, fallback_geo, tctx)

    mctx = MetricTransformContext(src_crs, target_crs, to_target, to_orig)
    return GeometryMeasurer(label=target_crs.authid() or code, metric_ctx=mctx)
