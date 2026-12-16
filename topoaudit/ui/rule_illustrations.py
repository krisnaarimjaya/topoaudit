"""
ui/rule_illustrations.py
Crisp vector QPainter illustrations for TopoAudit topology rules.
Renders clean schematic diagrams showing valid geometry (blue/teal)
and detected topology errors (bold red) at any DPI with zero external assets.
"""

from qgis.PyQt import QtCore, QtGui, QtWidgets

from .theme import get_theme_palette


class RuleIllustrationWidget(QtWidgets.QWidget):
    """Vector diagram widget illustrating a topology rule's error pattern."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rule_code = ""
        self._category = ""
        self._pal = get_theme_palette(self)
        self.setFixedSize(200, 124)

    def set_rule(self, rule_code: str, category: str = ""):
        self._rule_code = rule_code or ""
        self._category = category or ""
        self.update()

    def paintEvent(self, event):
        pal = get_theme_palette(self)
        self._pal = pal

        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)

        w, h = self.width(), self.height()

        # Card background
        bg_rect = QtCore.QRectF(1, 1, w - 2, h - 2)
        p.setPen(QtGui.QPen(QtGui.QColor(pal["illus_border"]), 1.2))
        p.setBrush(QtGui.QColor(pal["illus_bg"]))
        p.drawRoundedRect(bg_rect, 6, 6)

        # Subtle grid background
        grid_pen = QtGui.QPen(QtGui.QColor(pal["illus_grid"]), 1.0)
        p.setPen(grid_pen)
        for gx in range(20, w - 10, 20):
            p.drawLine(gx, 6, gx, h - 22)
        for gy in range(20, h - 20, 20):
            p.drawLine(6, gy, w - 6, gy)

        # Draw rule-specific diagram in area (10, 8, w-20, h-30)
        draw_fn = getattr(self, f"_draw_{self._rule_code.lower()}", self._draw_default)
        draw_fn(p, w, h)

        # Bottom legend strip
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(pal["illus_footer_bg"]))
        p.drawRoundedRect(QtCore.QRectF(2, h - 22, w - 4, 20), 4, 4)

        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)

        # Blue dot = Feature, Red dot = Error
        p.setBrush(QtGui.QColor(pal["illus_blue"]))
        p.drawEllipse(QtCore.QPointF(14, h - 12), 3.5, 3.5)
        p.setPen(QtGui.QColor(pal["illus_legend_fg"]))
        p.drawText(QtCore.QRectF(21, h - 20, 62, 16), QtCore.Qt.AlignVCenter, "Feature A")

        if self._rule_code.startswith("INTER_"):
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(pal["illus_teal"]))
            p.drawEllipse(QtCore.QPointF(86, h - 12), 3.5, 3.5)
            p.setPen(QtGui.QColor(pal["illus_legend_fg"]))
            p.drawText(QtCore.QRectF(93, h - 20, 44, 16), QtCore.Qt.AlignVCenter, "Ref B")
            err_x = 140
        else:
            err_x = 122

        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(pal["illus_red"]))
        p.drawEllipse(QtCore.QPointF(err_x, h - 12), 3.5, 3.5)
        p.setPen(QtGui.QColor(pal["illus_red"]))
        p.drawText(QtCore.QRectF(err_x + 7, h - 20, 50, 16), QtCore.Qt.AlignVCenter, "Error")

        p.end()

    # ------------------------------------------------------------------
    # Helper pens / brushes
    # ------------------------------------------------------------------

    def _pen_blue(self, width: float = 2.2) -> QtGui.QPen:
        return QtGui.QPen(QtGui.QColor(self._pal["illus_blue"]), width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)

    def _pen_teal(self, width: float = 2.0) -> QtGui.QPen:
        return QtGui.QPen(QtGui.QColor(self._pal["illus_teal"]), width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)

    def _pen_red(self, width: float = 2.8) -> QtGui.QPen:
        return QtGui.QPen(QtGui.QColor(self._pal["illus_red"]), width, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)

    def _draw_error_dot(self, p: QtGui.QPainter, x: float, y: float, r: float = 5.0):
        p.setPen(QtGui.QPen(QtGui.QColor(self._pal["illus_dot_outline"]), 1.6))
        p.setBrush(QtGui.QColor(self._pal["illus_red"]))
        p.drawEllipse(QtCore.QPointF(x, y), r, r)

    def _draw_node_dot(self, p: QtGui.QPainter, x: float, y: float, r: float = 3.2, color: str = ""):
        dot_color = color if color else self._pal["illus_blue_dark"]
        p.setPen(QtGui.QPen(QtGui.QColor(self._pal["illus_dot_outline"]), 1.0))
        p.setBrush(QtGui.QColor(dot_color))
        p.drawEllipse(QtCore.QPointF(x, y), r, r)

    # ------------------------------------------------------------------
    # Polygon Rules
    # ------------------------------------------------------------------

    def _draw_must_not_overlap(self, p: QtGui.QPainter, w: int, h: int):
        poly1 = QtCore.QRectF(30, 18, 86, 64)
        poly2 = QtCore.QRectF(84, 28, 86, 62)
        overlap = poly1.intersected(poly2)

        p.setPen(self._pen_blue(1.8))
        p.setBrush(QtGui.QColor(37, 99, 235, 38))
        p.drawRect(poly1)
        p.drawRect(poly2)

        p.setPen(self._pen_red(2.0))
        p.setBrush(QtGui.QBrush(QtGui.QColor(220, 38, 38, 120), QtCore.Qt.BDiagPattern))
        p.drawRect(overlap)

    def _draw_polygon_gaps(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(1.8))
        p.setBrush(QtGui.QColor(37, 99, 235, 38))
        p1 = QtGui.QPolygonF([QtCore.QPointF(26, 16), QtCore.QPointF(100, 16), QtCore.QPointF(92, 54), QtCore.QPointF(26, 54)])
        p2 = QtGui.QPolygonF([QtCore.QPointF(100, 16), QtCore.QPointF(174, 16), QtCore.QPointF(174, 54), QtCore.QPointF(110, 54)])
        p3 = QtGui.QPolygonF([QtCore.QPointF(26, 54), QtCore.QPointF(92, 54), QtCore.QPointF(100, 66), QtCore.QPointF(110, 54), QtCore.QPointF(174, 54), QtCore.QPointF(174, 88), QtCore.QPointF(26, 88)])
        p.drawPolygon(p1)
        p.drawPolygon(p2)
        p.drawPolygon(p3)

        # Triangular gap in the middle
        gap = QtGui.QPolygonF([QtCore.QPointF(100, 16), QtCore.QPointF(110, 54), QtCore.QPointF(100, 66), QtCore.QPointF(92, 54)])
        p.setPen(self._pen_red(2.0))
        p.setBrush(QtGui.QColor(220, 38, 38, 130))
        p.drawPolygon(gap)

    # ------------------------------------------------------------------
    # Line Rules
    # ------------------------------------------------------------------

    def _draw_line_must_not_intersect(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.4))
        p.drawLine(32, 82, 168, 22)
        p.drawLine(36, 22, 164, 84)
        self._draw_error_dot(p, 100, 52, 5.5)

    def _draw_line_must_not_overlap(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.4))
        p.drawLine(24, 68, 72, 46)
        p.drawLine(72, 46, 132, 46)
        p.drawLine(132, 46, 174, 26)
        p.drawLine(30, 28, 72, 46)
        p.drawLine(132, 46, 170, 72)

        # Highlight overlapping segment
        p.setPen(self._pen_red(4.2))
        p.drawLine(72, 46, 132, 46)

    def _draw_must_not_have_dangles(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.4))
        # Open line network (two main lines + connected junctions, no closed box)
        p.drawLine(24, 28, 176, 28)   # Top trunk line
        p.drawLine(58, 28, 58, 84)    # Left branch
        p.drawLine(146, 28, 146, 84)  # Right branch
        # Undershoot dangling branch (stops short of right branch)
        p.drawLine(58, 60, 122, 60)

        # Normal connected junction nodes
        self._draw_node_dot(p, 58, 28)
        self._draw_node_dot(p, 146, 28)
        self._draw_node_dot(p, 58, 60)
        # Red error dot at free dangling endpoint (undershoot)
        self._draw_error_dot(p, 122, 60, 5.5)

    def _draw_line_must_not_have_pseudo_nodes(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.4))
        p.drawLine(26, 62, 100, 46)
        p.drawLine(100, 46, 174, 34)
        self._draw_node_dot(p, 26, 62)
        self._draw_node_dot(p, 174, 34)
        # Unnecessary degree-2 node in the middle
        self._draw_error_dot(p, 100, 46, 5.5)

    def _draw_must_not_self_intersect(self, p: QtGui.QPainter, w: int, h: int):
        # Single continuous line forming an alpha-loop crossing itself cleanly at (96, 54)
        path = QtGui.QPainterPath()
        path.moveTo(28, 80)
        path.lineTo(132, 40)              # Passes through (96, 54)
        path.cubicTo(172, 24, 174, 82, 132, 70)
        path.lineTo(44, 32)               # Crosses back through exact point (96, 54)
        p.setPen(self._pen_blue(2.4))
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawPath(path)

        # Endpoints of the single line feature
        self._draw_node_dot(p, 28, 80, 3.2)
        self._draw_node_dot(p, 44, 32, 3.2)
        # Exact self-intersection point
        self._draw_error_dot(p, 96, 54, 5.5)

    def _draw_line_must_not_self_overlap(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.4))
        p.drawLine(28, 66, 74, 46)
        p.drawLine(74, 46, 156, 46)
        # Folded back segment
        p.setPen(self._pen_red(4.0))
        p.drawLine(108, 46, 156, 46)
        # Arrow head showing fold-back
        p.setPen(self._pen_red(2.0))
        p.drawLine(156, 46, 146, 39)
        p.drawLine(156, 46, 146, 53)

    def _draw_must_be_single_part(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_red(2.6))
        # Part 1
        p.drawLine(28, 66, 78, 34)
        # Part 2 (disconnected, same FID)
        p.drawLine(122, 66, 172, 34)

        # Dashed link indicating same multipart feature
        dash = QtGui.QPen(QtGui.QColor("#DC2626"), 1.3, QtCore.Qt.DashLine)
        p.setPen(dash)
        p.drawLine(78, 34, 122, 66)

        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red_text"]))
        p.drawText(QtCore.QRectF(26, 70, 52, 16), QtCore.Qt.AlignCenter, "Part 1")
        p.drawText(QtCore.QRectF(122, 70, 52, 16), QtCore.Qt.AlignCenter, "Part 2")

    # ------------------------------------------------------------------
    # Point & General Rules
    # ------------------------------------------------------------------

    def _draw_point_duplicates(self, p: QtGui.QPainter, w: int, h: int):
        # Normal disjoint points
        for x, y in [(38, 32), (160, 30), (48, 74), (154, 72)]:
            self._draw_node_dot(p, x, y, 4.2, "#2563EB")

        # Coincident duplicate points in center
        p.setPen(QtGui.QPen(QtGui.QColor("#DC2626"), 1.8))
        p.setBrush(QtGui.QColor(220, 38, 38, 45))
        p.drawEllipse(QtCore.QPointF(100, 52), 14, 14)
        self._draw_error_dot(p, 98, 51, 4.5)
        self._draw_error_dot(p, 102, 53, 4.5)

    def _draw_duplicate_vertices(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.2))
        pts = [QtCore.QPointF(28, 70), QtCore.QPointF(72, 30), QtCore.QPointF(124, 62), QtCore.QPointF(172, 28)]
        p.drawPolyline(QtGui.QPolygonF(pts))
        for pt in (pts[0], pts[1], pts[3]):
            self._draw_node_dot(p, pt.x(), pt.y(), 3.6)
        # Double vertex at pts[2]
        p.setPen(QtGui.QPen(QtGui.QColor("#DC2626"), 1.5))
        p.setBrush(QtGui.QColor(220, 38, 38, 45))
        p.drawEllipse(pts[2], 11, 11)
        self._draw_error_dot(p, pts[2].x() - 2, pts[2].y(), 3.8)
        self._draw_error_dot(p, pts[2].x() + 2, pts[2].y(), 3.8)

    def _draw_ogc_validity(self, p: QtGui.QPainter, w: int, h: int):
        # Bowtie self-intersecting invalid polygon
        bowtie = QtGui.QPolygonF([
            QtCore.QPointF(34, 20),
            QtCore.QPointF(166, 84),
            QtCore.QPointF(166, 20),
            QtCore.QPointF(34, 84),
        ])
        p.setPen(self._pen_blue(1.8))
        p.setBrush(QtGui.QColor(37, 99, 235, 45))
        p.drawPolygon(bowtie)
        self._draw_error_dot(p, 100, 52, 5.5)

    # ------------------------------------------------------------------
    # Inter-Layer Rules
    # ------------------------------------------------------------------

    def _draw_inter_point_in_polygon(self, p: QtGui.QPainter, w: int, h: int):
        # Reference polygon (Teal)
        poly = QtCore.QRectF(30, 18, 96, 68)
        p.setPen(self._pen_teal(2.0))
        p.setBrush(QtGui.QColor(13, 148, 136, 35))
        p.drawRect(poly)

        # Valid points inside
        self._draw_node_dot(p, 62, 42, 4.2, "#2563EB")
        self._draw_node_dot(p, 96, 64, 4.2, "#2563EB")
        # Error point outside
        self._draw_error_dot(p, 160, 48, 5.5)

    def _draw_inter_boundary_covered_by_line(self, p: QtGui.QPainter, w: int, h: int):
        poly = QtCore.QRectF(42, 18, 116, 68)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(37, 99, 235, 32))
        p.drawRect(poly)

        # 3 sides covered by Ref Line (Teal)
        p.setPen(self._pen_teal(2.6))
        p.drawLine(42, 18, 158, 18)
        p.drawLine(42, 18, 42, 86)
        p.drawLine(42, 86, 158, 86)

        # 1 side NOT covered -> Red error edge
        p.setPen(self._pen_red(3.4))
        p.drawLine(158, 18, 158, 86)

    def _draw_inter_line_crosses_poly_boundary(self, p: QtGui.QPainter, w: int, h: int):
        poly = QtCore.QRectF(56, 18, 92, 68)
        p.setPen(self._pen_teal(2.0))
        p.setBrush(QtGui.QColor(13, 148, 136, 35))
        p.drawRect(poly)

        # Line crossing polygon boundary
        p.setPen(self._pen_blue(2.4))
        p.drawLine(24, 62, 176, 40)
        self._draw_error_dot(p, 56, 57, 5.0)
        self._draw_error_dot(p, 148, 44, 5.0)

    def _draw_inter_line_must_not_intersect_polygon(self, p: QtGui.QPainter, w: int, h: int):
        poly = QtCore.QRectF(54, 18, 92, 66)
        p.setPen(self._pen_teal(2.0))
        p.setBrush(QtGui.QColor(13, 148, 136, 38))
        p.drawRect(poly)

        # Line outside in blue, offending segment inside polygon in bold red
        p.setPen(self._pen_blue(2.4))
        p.drawLine(22, 54, 54, 50)
        p.drawLine(146, 38, 178, 34)
        p.setPen(self._pen_red(3.2))
        p.drawLine(54, 50, 146, 38)
        self._draw_error_dot(p, 100, 44, 4.2)

    def _draw_inter_line_must_be_covered_by_polygon(self, p: QtGui.QPainter, w: int, h: int):
        poly = QtCore.QRectF(46, 20, 96, 62)
        p.setPen(self._pen_teal(2.0))
        p.setBrush(QtGui.QColor(13, 148, 136, 38))
        p.drawRect(poly)

        # Covered portion inside in blue, protruding portion outside in bold red
        p.setPen(self._pen_blue(2.4))
        p.drawLine(56, 50, 142, 50)
        p.setPen(self._pen_red(3.2))
        p.drawLine(142, 50, 178, 50)
        self._draw_error_dot(p, 178, 50, 4.2)

    def _draw_inter_line_max_crossings(self, p: QtGui.QPainter, w: int, h: int):
        # Reference line (river) straight across in teal
        p.setPen(self._pen_teal(2.4))
        p.drawLine(22, 52, 178, 52)

        # Target line (contour) weaving across it 3 times in blue
        pts = [
            QtCore.QPointF(30, 74),
            QtCore.QPointF(62, 26),
            QtCore.QPointF(100, 76),
            QtCore.QPointF(138, 26),
            QtCore.QPointF(170, 72),
        ]
        p.setPen(self._pen_blue(2.2))
        for i in range(len(pts) - 1):
            p.drawLine(pts[i], pts[i + 1])

        # Multiple crossings flagged in red
        self._draw_error_dot(p, 45, 52, 4.4)
        self._draw_error_dot(p, 81, 52, 4.4)
        self._draw_error_dot(p, 119, 52, 4.4)
        self._draw_error_dot(p, 155, 52, 4.4)

    def _draw_inter_polygon_must_not_overlap_layer(self, p: QtGui.QPainter, w: int, h: int):
        poly_a = QtCore.QRectF(28, 18, 86, 62)
        poly_b = QtCore.QRectF(86, 26, 86, 60)
        overlap = poly_a.intersected(poly_b)

        p.setPen(self._pen_blue(1.8))
        p.setBrush(QtGui.QColor(37, 99, 235, 38))
        p.drawRect(poly_a)

        p.setPen(self._pen_teal(1.8))
        p.setBrush(QtGui.QColor(13, 148, 136, 38))
        p.drawRect(poly_b)

        p.setPen(self._pen_red(2.2))
        p.setBrush(QtGui.QBrush(QtGui.QColor(220, 38, 38, 125), QtCore.Qt.BDiagPattern))
        p.drawRect(overlap)

    def _draw_inter_polygon_match_overlap(self, p: QtGui.QPainter, w: int, h: int):
        poly_b = QtCore.QRectF(42, 20, 88, 60)
        poly_a = QtCore.QRectF(72, 24, 88, 56)
        unmatched = QtCore.QRectF(130, 24, 30, 56)

        p.setPen(self._pen_teal(1.8))
        p.setBrush(QtGui.QColor(13, 148, 136, 38))
        p.drawRect(poly_b)

        p.setPen(self._pen_blue(1.8))
        p.setBrush(QtGui.QColor(37, 99, 235, 32))
        p.drawRect(poly_a)

        # Unmatched non-overlapping portion highlighted in red
        p.setPen(self._pen_red(2.2))
        p.setBrush(QtGui.QColor(220, 38, 38, 100))
        p.drawRect(unmatched)

    def _draw_inter_point_must_coincide_point(self, p: QtGui.QPainter, w: int, h: int):
        # Coinciding valid pair on left (teal ring + blue dot)
        self._draw_node_dot(p, 56, 50, 6.2, self._pal["illus_teal"])
        self._draw_node_dot(p, 56, 50, 3.2, self._pal["illus_blue"])

        # Shifted/unmatched point on right (teal ref vs red error point)
        self._draw_node_dot(p, 122, 50, 5.2, self._pal["illus_teal"])
        dash = QtGui.QPen(QtGui.QColor(self._pal["illus_red"]), 1.6, QtCore.Qt.DashLine)
        p.setPen(dash)
        p.drawLine(127, 50, 154, 38)
        self._draw_error_dot(p, 158, 36, 5.0)

    # ------------------------------------------------------------------
    # Morphology & Dimension Rules
    # ------------------------------------------------------------------

    def _draw_min_line_length(self, p: QtGui.QPainter, w: int, h: int):
        # Normal long line in blue
        p.setPen(self._pen_blue(2.4))
        p.drawLine(24, 34, 174, 34)
        self._draw_node_dot(p, 24, 34, 3.0)
        self._draw_node_dot(p, 174, 34, 3.0)

        # Short line below threshold in bold red with bracket/label
        p.setPen(self._pen_red(3.2))
        p.drawLine(84, 68, 114, 68)
        self._draw_error_dot(p, 84, 68, 3.8)
        self._draw_error_dot(p, 114, 68, 3.8)
        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red_text"]))
        p.drawText(QtCore.QRectF(62, 74, 76, 16), QtCore.Qt.AlignCenter, "< min L")

    def _draw_min_polygon_area(self, p: QtGui.QPainter, w: int, h: int):
        # Normal large polygon in blue
        big = QtCore.QRectF(24, 20, 96, 66)
        p.setPen(self._pen_blue(2.0))
        p.setBrush(QtGui.QColor(37, 99, 235, 38))
        p.drawRect(big)

        # Tiny sliver/island polygon below MMU in red
        small = QtCore.QRectF(142, 42, 24, 20)
        p.setPen(self._pen_red(2.2))
        p.setBrush(QtGui.QColor(220, 38, 38, 110))
        p.drawRect(small)
        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red_text"]))
        p.drawText(QtCore.QRectF(126, 66, 56, 16), QtCore.Qt.AlignCenter, "< MMU")

    def _draw_min_vertex_angle(self, p: QtGui.QPainter, w: int, h: int):
        # Polyline with a sharp acute spike (< 60 deg)
        pts = [
            QtCore.QPointF(24, 74),
            QtCore.QPointF(80, 68),
            QtCore.QPointF(112, 20),
            QtCore.QPointF(108, 70),
            QtCore.QPointF(176, 64),
        ]
        p.setPen(self._pen_blue(2.4))
        for i in range(len(pts) - 1):
            p.drawLine(pts[i], pts[i + 1])
        # Highlight sharp vertex & angle arc
        p.setPen(self._pen_red(2.0))
        p.setBrush(QtGui.QColor(220, 38, 38, 65))
        p.drawPie(QtCore.QRectF(96, 8, 32, 32), 235 * 16, 40 * 16)
        self._draw_error_dot(p, 112, 20, 4.8)
        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red_text"]))
        p.drawText(QtCore.QRectF(120, 14, 54, 16), QtCore.Qt.AlignLeft, "< 60°")

    def _draw_min_feature_spacing(self, p: QtGui.QPainter, w: int, h: int):
        # Two parallel lines too close together
        p.setPen(self._pen_blue(2.4))
        p.drawLine(28, 38, 172, 38)
        p.drawLine(28, 62, 172, 62)

        # Red shortest-distance connector
        dash = QtGui.QPen(QtGui.QColor(self._pal["illus_red"]), 2.0, QtCore.Qt.DashLine)
        p.setPen(dash)
        p.drawLine(100, 38, 100, 62)
        self._draw_error_dot(p, 100, 38, 3.6)
        self._draw_error_dot(p, 100, 62, 3.6)
        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red_text"]))
        p.drawText(QtCore.QRectF(108, 42, 60, 16), QtCore.Qt.AlignLeft, "< d min")

    def _draw_inter_max_displacement(self, p: QtGui.QPainter, w: int, h: int):
        # Teal reference source line (Ref B)
        ref_pts = [
            QtCore.QPointF(24, 68),
            QtCore.QPointF(70, 56),
            QtCore.QPointF(112, 62),
            QtCore.QPointF(172, 42),
        ]
        p.setPen(self._pen_teal(2.2))
        for i in range(len(ref_pts) - 1):
            p.drawLine(ref_pts[i], ref_pts[i + 1])

        # Blue generalized / shifted line (Feature A)
        eval_pts = [
            QtCore.QPointF(24, 64),
            QtCore.QPointF(72, 48),
            QtCore.QPointF(114, 24),
            QtCore.QPointF(172, 38),
        ]
        p.setPen(self._pen_blue(2.2))
        for i in range(len(eval_pts) - 1):
            p.drawLine(eval_pts[i], eval_pts[i + 1])

        # Bold red displacement vector between shifted vertex and nearest ref point
        p.setPen(QtGui.QPen(QtGui.QColor(self._pal["illus_red"]), 2.2, QtCore.Qt.DashLine))
        p.drawLine(QtCore.QPointF(114, 24), QtCore.QPointF(112, 62))
        self._draw_error_dot(p, 114, 24, 4.5)
        self._draw_error_dot(p, 112, 62, 3.5)

        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red"]))
        p.drawText(QtCore.QRectF(120, 34, 64, 16), QtCore.Qt.AlignLeft, "> d max")

    def _draw_attr_not_null(self, p: QtGui.QPainter, w: int, h: int):
        # Mini attribute table with one highlighted NULL cell
        p.setPen(self._pen_blue(1.5))
        p.setBrush(QtGui.QColor(37, 99, 235, 22))
        p.drawRoundedRect(QtCore.QRectF(26, 16, 148, 70), 4, 4)
        p.drawLine(26, 36, 174, 36)
        p.drawLine(86, 16, 86, 86)

        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_blue_dark"]))
        p.drawText(QtCore.QRectF(30, 18, 52, 16), QtCore.Qt.AlignCenter, "FID")
        p.drawText(QtCore.QRectF(90, 18, 80, 16), QtCore.Qt.AlignCenter, "CODE")

        font.setBold(False)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_legend_fg"]))
        p.drawText(QtCore.QRectF(30, 40, 52, 16), QtCore.Qt.AlignCenter, "101")
        p.drawText(QtCore.QRectF(90, 40, 80, 16), QtCore.Qt.AlignCenter, "AB01")
        p.drawText(QtCore.QRectF(30, 62, 52, 16), QtCore.Qt.AlignCenter, "102")

        p.setPen(self._pen_red(1.8))
        p.setBrush(QtGui.QColor(220, 38, 38, 45))
        p.drawRoundedRect(QtCore.QRectF(92, 60, 76, 20), 3, 3)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_red"]))
        p.drawText(QtCore.QRectF(92, 60, 76, 20), QtCore.Qt.AlignCenter, "NULL !")

    def _draw_attr_domain_values(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(1.5))
        p.setBrush(QtGui.QColor(37, 99, 235, 22))
        p.drawRoundedRect(QtCore.QRectF(22, 16, 156, 70), 4, 4)

        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_blue_dark"]))
        p.drawText(QtCore.QRectF(28, 20, 144, 16), QtCore.Qt.AlignLeft, "Domain: { A, B, C }")

        p.setPen(QtGui.QColor(self._pal["illus_teal"]))
        p.drawText(QtCore.QRectF(28, 42, 66, 16), QtCore.Qt.AlignLeft, "Val: A  OK")

        p.setPen(self._pen_red(1.8))
        p.setBrush(QtGui.QColor(220, 38, 38, 45))
        p.drawRoundedRect(QtCore.QRectF(28, 60, 144, 20), 3, 3)
        p.setPen(QtGui.QColor(self._pal["illus_red"]))
        p.drawText(QtCore.QRectF(28, 60, 144, 20), QtCore.Qt.AlignCenter, "Val: Z  (Invalid)")

    def _draw_attr_numeric_interval(self, p: QtGui.QPainter, w: int, h: int):
        # Number line ticks: 0, 20, 40, 60 with an off-interval point at 35
        p.setPen(self._pen_blue(2.0))
        p.drawLine(24, 56, 176, 56)
        font = QtGui.QFont()
        font.setPointSize(7)
        font.setBold(True)
        p.setFont(font)
        for x, lbl in ((34, "0"), (76, "20"), (118, "40"), (160, "60")):
            p.setPen(self._pen_blue(1.8))
            p.drawLine(x, 50, x, 62)
            p.setPen(QtGui.QColor(self._pal["illus_blue_dark"]))
            p.drawText(QtCore.QRectF(x - 14, 64, 28, 16), QtCore.Qt.AlignCenter, lbl)

        self._draw_error_dot(p, 106, 56, 5.0)
        p.setPen(QtGui.QColor(self._pal["illus_red"]))
        p.drawText(QtCore.QRectF(80, 22, 54, 18), QtCore.Qt.AlignCenter, "35 (!)")
        p.setPen(QtGui.QPen(QtGui.QColor(self._pal["illus_red"]), 1.6, QtCore.Qt.DashLine))
        p.drawLine(106, 38, 106, 50)

    def _draw_default(self, p: QtGui.QPainter, w: int, h: int):
        p.setPen(self._pen_blue(2.0))
        p.setBrush(QtGui.QColor(37, 99, 235, 30))
        p.drawRoundedRect(QtCore.QRectF(46, 22, 108, 60), 8, 8)
        font = QtGui.QFont()
        font.setPointSize(8)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QtGui.QColor(self._pal["illus_blue_dark"]))
        p.drawText(QtCore.QRectF(46, 22, 108, 60), QtCore.Qt.AlignCenter, self._category or "TOPOLOGY")
