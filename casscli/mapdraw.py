# -*- coding: utf-8 -*-
"""CASS entity adapters supplied to cassmap.write_cass by the CLI."""
from __future__ import annotations

from . import entities


class CassDrawer:
    """Translate the write_cass drawer protocol to native CASS feature helpers."""

    def __init__(self, timeout: float = 60.0):
        self.timeout = timeout

    def draw_line(self, feature_code: str, points, closed: bool = False):
        pts = ";".join(f"{float(x):.10g},{float(y):.10g}"
                       for x, y in points)
        return entities.feature_draw_line(feature_code, pts, closed=closed,
                                          timeout=self.timeout)

    def draw_point(self, feature_code: str, x: float, y: float):
        return entities.feature_draw(feature_code, f"{float(x):.10g},{float(y):.10g},0",
                                     timeout=self.timeout)

    def draw_text(self, text: str, x: float, y: float, height: float, layer: str):
        return entities.draw("text", at=f"{float(x):.10g},{float(y):.10g}",
                             text=text, height=float(height), layer=layer)
