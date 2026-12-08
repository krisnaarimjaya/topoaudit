"""
ui/theme.py
Adaptive Light / Dark Mode palette helper for TopoAudit UI.
Automatically detects the active QGIS / OS QPalette (Light, Night Mapping, Blend of Gray)
and exposes high-contrast semantic color tokens for Qt5 and Qt6.
"""

from typing import Dict, Optional

from qgis.PyQt import QtGui, QtWidgets


LIGHT_PALETTE: Dict[str, str] = {
    "header_grad_start": "#0F172A",
    "header_grad_end": "#1E293B",
    "header_border": "#1E293B",
    "card_bg": "#FFFFFF",
    "card_border": "#CBD5E1",
    "card_title": "#64748B",
    "btn_bg": "#F8FAFC",
    "btn_fg": "#0F172A",
    "btn_border": "#CBD5E1",
    "btn_hover_bg": "#E2E8F0",
    "btn_hover_border": "#94A3B8",
    "btn_disabled_bg": "#F1F5F9",
    "btn_disabled_fg": "#94A3B8",
    "btn_disabled_border": "#E2E8F0",
    "muted_text": "#475569",
    "subtle_text": "#64748B",
    "body_text": "#0F172A",
    "disabled_text": "#94A3B8",
    "preview_bg": "#EFF6FF",
    "preview_border": "#BFDBFE",
    "preview_title": "#0F172A",
    "preview_badge": "#0369A1",
    "preview_hint": "#1E3A8A",
    "preview_tip": "#475569",
    "summary_neutral_bg": "#F8FAFC",
    "summary_neutral_fg": "#334155",
    "summary_neutral_border": "#CBD5E1",
    "summary_warn_bg": "#FEF3C7",
    "summary_warn_fg": "#92400E",
    "summary_warn_border": "#FDE68A",
    "summary_ok_bg": "#ECFDF5",
    "summary_ok_fg": "#065F46",
    "summary_ok_border": "#A7F3D0",
    "status_ok": "#16A34A",
    "status_warn": "#D97706",
    "status_crit": "#DC2626",
    "status_exception": "#64748B",
    "status_open": "#0F172A",
    "kpi_sources": "#0284C7",
    "kpi_layers": "#2563EB",
    "kpi_features": "#10B981",
    "kpi_empty": "#F59E0B",
    "kpi_nosrid": "#EF4444",
    "kpi_err_total": "#DC2626",
    "kpi_err_crit": "#EF4444",
    "kpi_err_warn": "#F59E0B",
    "toolbtn_bg": "#FFFFFF",
    "toolbtn_fg": "#0F172A",
    "toolbtn_border": "#CBD5E1",
    "illus_bg": "#FFFFFF",
    "illus_border": "#CBD5E1",
    "illus_grid": "#F1F5F9",
    "illus_footer_bg": "#F8FAFC",
    "illus_legend_fg": "#334155",
    "illus_dot_outline": "#FFFFFF",
    "illus_blue": "#2563EB",
    "illus_blue_dark": "#1E40AF",
    "illus_teal": "#0D9488",
    "illus_red": "#DC2626",
    "illus_red_text": "#B91C1C",
}

DARK_PALETTE: Dict[str, str] = {
    "header_grad_start": "#0B1120",
    "header_grad_end": "#1E293B",
    "header_border": "#334155",
    "card_bg": "#1E293B",
    "card_border": "#334155",
    "card_title": "#94A3B8",
    "btn_bg": "#334155",
    "btn_fg": "#F1F5F9",
    "btn_border": "#475569",
    "btn_hover_bg": "#475569",
    "btn_hover_border": "#64748B",
    "btn_disabled_bg": "#1E293B",
    "btn_disabled_fg": "#64748B",
    "btn_disabled_border": "#334155",
    "muted_text": "#CBD5E1",
    "subtle_text": "#94A3B8",
    "body_text": "#F1F5F9",
    "disabled_text": "#64748B",
    "preview_bg": "#172554",
    "preview_border": "#1D4ED8",
    "preview_title": "#F8FAFC",
    "preview_badge": "#38BDF8",
    "preview_hint": "#DBEAFE",
    "preview_tip": "#94A3B8",
    "summary_neutral_bg": "#1E293B",
    "summary_neutral_fg": "#CBD5E1",
    "summary_neutral_border": "#334155",
    "summary_warn_bg": "#451A03",
    "summary_warn_fg": "#FDE68A",
    "summary_warn_border": "#B45309",
    "summary_ok_bg": "#064E3B",
    "summary_ok_fg": "#A7F3D0",
    "summary_ok_border": "#047857",
    "status_ok": "#4ADE80",
    "status_warn": "#FBBF24",
    "status_crit": "#F87171",
    "status_exception": "#94A3B8",
    "status_open": "#F1F5F9",
    "kpi_sources": "#38BDF8",
    "kpi_layers": "#60A5FA",
    "kpi_features": "#34D399",
    "kpi_empty": "#FBBF24",
    "kpi_nosrid": "#F87171",
    "kpi_err_total": "#F87171",
    "kpi_err_crit": "#FB7185",
    "kpi_err_warn": "#FBBF24",
    "toolbtn_bg": "#1E293B",
    "toolbtn_fg": "#F1F5F9",
    "toolbtn_border": "#475569",
    "illus_bg": "#0F172A",
    "illus_border": "#334155",
    "illus_grid": "#1E293B",
    "illus_footer_bg": "#1E293B",
    "illus_legend_fg": "#CBD5E1",
    "illus_dot_outline": "#0F172A",
    "illus_blue": "#60A5FA",
    "illus_blue_dark": "#93C5FD",
    "illus_teal": "#2DD4BF",
    "illus_red": "#F87171",
    "illus_red_text": "#FCA5A5",
}


def is_dark_theme(widget: Optional[QtWidgets.QWidget] = None) -> bool:
    """Return True if the active QGIS / application palette is dark."""
    pal = None
    if widget is not None:
        pal = widget.palette()
    else:
        app = QtWidgets.QApplication.instance()
        if app is not None:
            pal = app.palette()
    if pal is None:
        return False
    bg = pal.color(QtGui.QPalette.ColorRole.Window)
    return bg.lightness() < 128


def get_theme_palette(widget: Optional[QtWidgets.QWidget] = None, force_dark: Optional[bool] = None) -> Dict[str, str]:
    """Return the semantic color token dict for Light or Dark mode."""
    dark = is_dark_theme(widget) if force_dark is None else bool(force_dark)
    return DARK_PALETTE if dark else LIGHT_PALETTE
