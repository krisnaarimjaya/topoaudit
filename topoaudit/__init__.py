"""
TopoAudit - QGIS Plugin & Multi-Format Spatial QC Engine
"""

__version__ = "2.0.0"
__plugin_name__ = "TopoAudit"


def classFactory(iface):
    """QGIS Plugin entry point."""
    from .plugin import TopoAuditPlugin
    return TopoAuditPlugin(iface)
