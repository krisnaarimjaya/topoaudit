"""
ui/map_preview.py
Live QGIS Map Canvas preview for TopoAudit topology errors:
- Renders separated Point, Line, and Polygon memory layers under a 'TopoAudit Errors' group
- Applies high-contrast QC symbology automatically
- Provides one-click Zoom & Flash on the Map Canvas for any selected TopologyError
"""

from typing import List, Optional

from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)

from ..core.models import TopologyError
from ..exporters.spatial_exporter import build_memory_error_layers

ERROR_GROUP_NAME = "TopoAudit Errors"


class MapPreviewManager:
    """Manages temporary error preview layers and zoom/flash interactions on the QGIS Map Canvas."""

    def __init__(self, iface):
        self.iface = iface

    def clear_preview_layers(self) -> None:
        """Remove previously created TopoAudit preview layers and group from the QGIS project."""
        project = QgsProject.instance()
        if not project:
            return

        to_remove = [
            lyr_id
            for lyr_id, lyr in project.mapLayers().items()
            if lyr.customProperty("topoaudit_error_layer")
        ]
        if to_remove:
            project.removeMapLayers(to_remove)

        root = project.layerTreeRoot()
        group = root.findGroup(ERROR_GROUP_NAME)
        if group is not None and len(group.children()) == 0:
            root.removeChildNode(group)

        if self.iface and self.iface.mapCanvas():
            self.iface.mapCanvas().refresh()

    def render_errors(self, errors: List[TopologyError]) -> int:
        """
        Create styled memory layers for all errors and add them to the top of the QGIS Layer Panel.
        Returns the number of layers added.
        """
        self.clear_preview_layers()
        if not errors:
            return 0

        project = QgsProject.instance()
        if not project:
            return 0

        mem_layers = build_memory_error_layers(errors)
        if not mem_layers:
            return 0

        root = project.layerTreeRoot()
        group = root.findGroup(ERROR_GROUP_NAME)
        if group is None:
            group = root.insertGroup(0, ERROR_GROUP_NAME)

        for geom_key, lyr in mem_layers:
            self._apply_error_style(lyr, geom_key)
            project.addMapLayer(lyr, False)
            group.addLayer(lyr)

        if self.iface and self.iface.mapCanvas():
            self.iface.mapCanvas().refresh()

        return len(mem_layers)

    def remove_error_features(self, resolved_errors: List[TopologyError]) -> None:
        """
        Incrementally delete only the newly resolved (FIXED / EXCEPTION) markers from
        existing preview memory layers in O(N) without rebuilding 200k+ WKT features.
        """
        if not resolved_errors:
            return
        project = QgsProject.instance()
        if not project:
            return

        target_keys = {
            (
                e.layer_name,
                e.rule_type,
                str(e.feature_id),
                str(e.ref_feature_id) if e.ref_feature_id is not None else "",
            )
            for e in resolved_errors
        }
        changed_any = False
        for lyr in project.mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or not lyr.customProperty("topoaudit_error_layer"):
                continue
            del_ids = []
            for feat in lyr.getFeatures():
                fkey = (
                    str(feat["layer_name"] or ""),
                    str(feat["rule_type"] or ""),
                    str(feat["fid_a"] or ""),
                    str(feat["fid_b"] or ""),
                )
                if fkey in target_keys:
                    del_ids.append(feat.id())
            if del_ids:
                lyr.dataProvider().deleteFeatures(del_ids)
                lyr.updateExtents()
                lyr.triggerRepaint()
                changed_any = True
        if changed_any and self.iface and self.iface.mapCanvas():
            self.iface.mapCanvas().refresh()

    def select_error_feature(self, error: TopologyError) -> None:
        """Highlight the matching feature on TopoAudit preview error layers (Table -> Map sync)."""
        project = QgsProject.instance()
        if not project:
            return

        target_key = (
            error.layer_name,
            error.rule_type,
            str(error.feature_id),
            str(error.ref_feature_id) if error.ref_feature_id is not None else "",
        )
        for lyr in project.mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or not lyr.customProperty("topoaudit_error_layer"):
                continue
            match_ids = []
            for feat in lyr.getFeatures():
                feat_key = (
                    str(feat["layer_name"] or ""),
                    str(feat["rule_type"] or ""),
                    str(feat["fid_a"] or ""),
                    str(feat["fid_b"] or ""),
                )
                if feat_key == target_key:
                    match_ids.append(feat.id())
            if match_ids:
                lyr.selectByIds(match_ids)
            elif lyr.selectedFeatureCount() > 0:
                lyr.removeSelection()

    def zoom_and_flash(self, error: TopologyError) -> bool:
        """Zoom the QGIS Map Canvas to the error geometry and flash it visibly."""
        if not self.iface or not self.iface.mapCanvas():
            return False

        canvas = self.iface.mapCanvas()
        geom: Optional[QgsGeometry] = None
        if error.geometry_wkt:
            geom = QgsGeometry.fromWkt(error.geometry_wkt)
        if (not geom or geom.isEmpty()) and error.coord_x is not None and error.coord_y is not None:
            geom = QgsGeometry.fromPointXY(QgsPointXY(error.coord_x, error.coord_y))

        if not geom or geom.isEmpty():
            return False

        # Resolve source CRS and transform to canvas CRS if needed
        src_crs = QgsCoordinateReferenceSystem()
        if error.crs_auth_id:
            if error.crs_auth_id.startswith(("EPSG:", "ESRI:", "OGC:", "IAU")):
                src_crs = QgsCoordinateReferenceSystem(error.crs_auth_id)
            else:
                src_crs.createFromWkt(error.crs_auth_id)

        canvas_crs = canvas.mapSettings().destinationCrs()
        display_geom = QgsGeometry(geom)
        if src_crs.isValid() and canvas_crs.isValid() and src_crs != canvas_crs:
            xform = QgsCoordinateTransform(src_crs, canvas_crs, QgsProject.instance().transformContext())
            display_geom.transform(xform)

        bbox = display_geom.boundingBox()
        if bbox.isEmpty() or (bbox.width() == 0 and bbox.height() == 0):
            # Point or tiny geometry: pad extent based on CRS unit
            pad = 0.0005 if canvas_crs.isGeographic() else 25.0
            cx, cy = bbox.center().x(), bbox.center().y()
            bbox = QgsRectangle(cx - pad, cy - pad, cx + pad, cy + pad)
        else:
            bbox.scale(2.0)

        canvas.setExtent(bbox)
        canvas.refresh()

        # Flash the exact error geometry on the Map Canvas
        try:
            canvas.flashGeometries(
                [display_geom],
                canvas_crs,
                QColor(239, 68, 68, 220),
                QColor(254, 202, 202, 160),
                flashes=3,
                duration=450,
            )
        except Exception as exc:
            _ = exc

        return True

    @staticmethod
    def _apply_error_style(layer: QgsVectorLayer, geom_key: str) -> None:
        if geom_key == "Point":
            sym = QgsMarkerSymbol.createSimple({
                "name": "circle",
                "color": "#EF4444",
                "outline_color": "#FFFFFF",
                "outline_width": "0.6",
                "size": "3.6",
            })
        elif geom_key == "LineString":
            sym = QgsLineSymbol.createSimple({
                "color": "#DC2626",
                "width": "1.1",
                "capstyle": "round",
            })
        else:
            sym = QgsFillSymbol.createSimple({
                "color": "239,68,68,95",
                "outline_color": "#B91C1C",
                "outline_width": "0.7",
            })
        layer.setRenderer(QgsSingleSymbolRenderer(sym))
