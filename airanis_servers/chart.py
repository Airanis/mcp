"""Charts: the model gives rows of data and which fields go where; the server builds a bounded Vega-Lite chart and
gives it to the person as a picture (their Creations). `python -m airanis_servers.chart` (CHART_MCP_PORT, 8417).
CHART_MAX_ROWS (2000)."""
from __future__ import annotations

import json
import os
from typing import Annotated, Literal

from airanis_mcp import McpService, tool

from .common import say

MAX_ROWS = max(10, int(os.environ.get("CHART_MAX_ROWS", "2000")))
MAX_JSON_BYTES = 2_000_000
FIELD_TYPES = ("nominal", "ordinal", "quantitative", "temporal")
THEMES = {"light": {"background": "#ffffff", "text": "#172033", "muted": "#5d6880", "grid": "#e6eaf0", "scheme": "tableau10"},
          "dark": {"background": "#111827", "text": "#f3f4f6", "muted": "#cbd5e1", "grid": "#374151", "scheme": "category20"}}
FieldType = Literal["nominal", "ordinal", "quantitative", "temporal"]


def text(value, limit=180) -> str:
    return " ".join(str(value or "").split())[:limit]


def rows(data) -> list[dict]:
    if not isinstance(data, list) or not data:
        raise ValueError("data must be a non-empty list of objects")
    if len(data) > MAX_ROWS:
        raise ValueError(f"more than {MAX_ROWS} rows")
    out = []
    for i, row in enumerate(data):
        if not isinstance(row, dict) or len(row) > 50:
            raise ValueError(f"data[{i}] must be an object of at most 50 fields")
        item = {}
        for key, value in row.items():
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError(f"data[{i}].{key} must be a simple value")
            if text(key, 80):
                item[text(key, 80)] = value
        out.append(item)
    if len(json.dumps(out, ensure_ascii=False).encode()) > MAX_JSON_BYTES:
        raise ValueError("data too large")
    return out


def field(data, name, label) -> str:
    name = text(name, 80)
    if not name:
        raise ValueError(f"{label} is required")
    if not any(name in r for r in data):
        raise ValueError(f"field {name!r} is not in the data")
    return name


def spec(title, chart_type, data, x_field, y_field, color_field="", x_type="nominal", y_type="quantitative",
         color_type="nominal", x_title="", y_title="", color_title="", description="", y_reverse=False,
         theme="light", width=900, height=500) -> dict:
    data = rows(data)
    x, y = field(data, x_field, "x_field"), field(data, y_field, "y_field")
    color = field(data, color_field, "color_field") if color_field else ""
    x_type = x_type if x_type in FIELD_TYPES else "nominal"
    y_type = y_type if y_type in FIELD_TYPES else "quantitative"
    color_type = color_type if color_type in FIELD_TYPES else "nominal"
    t = THEMES.get(theme, THEMES["light"])
    out = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "title": {"text": text(title) or "Chart", "anchor": "start", **({"subtitle": text(description, 500)} if description else {})},
        "width": max(320, min(int(width), 1400)), "height": max(240, min(int(height), 900)),
        "background": t["background"], "data": {"values": data},
        "config": {"background": t["background"], "title": {"color": t["text"], "fontSize": 24, "subtitleColor": t["muted"]},
                   "axis": {"labelColor": t["muted"], "titleColor": t["text"], "gridColor": t["grid"], "domainColor": t["grid"],
                            "tickColor": t["grid"], "labelFontSize": 13, "titleFontSize": 14, "labelLimit": 180},
                   "legend": {"labelColor": t["muted"], "titleColor": t["text"], "orient": "bottom", "labelFontSize": 13},
                   "view": {"stroke": "transparent"}, "range": {"category": {"scheme": t["scheme"]}}},
    }
    # Categories keep the order given (months, steps…), not alphabetical order.
    enc_x = {"field": x, "type": x_type, "title": text(x_title, 100) or x, **({"sort": None} if x_type in ("nominal", "ordinal") else {})}
    enc_y = {"field": y, "type": y_type, "title": text(y_title, 100) or y, **({"scale": {"reverse": True}} if y_reverse else {})}
    tips = [{"field": f, "type": k} for f, k in ((x, x_type), (y, y_type), (color, color_type)) if f]
    if chart_type in ("pie", "donut"):
        out["mark"] = {"type": "arc", "innerRadius": 90 if chart_type == "donut" else 0, "padAngle": 0.015, "cornerRadius": 3}
        out["encoding"] = {"theta": {"field": y, "type": "quantitative", "stack": True},
                           "color": {"field": x, "type": x_type, "title": enc_x["title"], "sort": None}, "tooltip": tips[:2]}
    elif chart_type == "heatmap":
        if not color:
            raise ValueError("a heatmap needs color_field")
        out["mark"] = {"type": "rect", "cornerRadius": 2}
        out["encoding"] = {"x": enc_x, "y": enc_y, "tooltip": tips,
                           "color": {"field": color, "type": "quantitative", "title": text(color_title, 100) or color}}
    else:
        marks = {"bar": {"type": "bar", "cornerRadiusEnd": 5}, "line": {"type": "line", "point": True, "strokeWidth": 3},
                 "area": {"type": "area", "line": True, "opacity": 0.72},
                 "scatter": {"type": "point", "filled": True, "size": 110, "opacity": 0.82}}
        if chart_type not in marks:
            raise ValueError(f"unknown chart_type {chart_type}")
        out["mark"] = marks[chart_type]
        out["encoding"] = {"x": enc_x, "y": enc_y, "tooltip": tips}
        if color:
            out["encoding"]["color"] = {"field": color, "type": color_type, "title": text(color_title, 100) or color}
    return out


class Chart(McpService):
    name = "chart"
    instructions = "Charts from data really present in the conversation or given by another tool. Never invent values."
    port = 8417

    @tool(readonly=True)
    def create_chart(self, title: Annotated[str, "Short, descriptive title"],
                     chart_type: Literal["bar", "line", "area", "scatter", "pie", "donut", "heatmap"],
                     data: Annotated[list[dict], "Rows of data, simple values only"],
                     x_field: Annotated[str, "Exact field for the X axis (or the slices of a pie)"],
                     y_field: Annotated[str, "Exact numeric field for the Y axis (or the size of the slices)"],
                     color_field: Annotated[str, "Optional series field; required for a heatmap"] = "",
                     x_type: FieldType = "nominal", y_type: FieldType = "quantitative", color_type: FieldType = "nominal",
                     x_title: str = "", y_title: str = "", color_title: str = "",
                     description: Annotated[str, "Optional subtitle"] = "",
                     y_reverse: Annotated[bool, "Reversed Y axis (a depth going down)"] = False,
                     theme: Literal["light", "dark"] = "light") -> str:
        """Makes a chart from rows of data and gives it to the person as a picture. Never invent missing values."""
        import vl_convert as vlc
        try:
            chart = spec(title, chart_type, data, x_field, y_field, color_field, x_type, y_type, color_type,
                         x_title, y_title, color_title, description, y_reverse, theme)
            png = vlc.vegalite_to_png(chart, scale=2)
        except Exception as exc:
            return f"No chart: {exc}"
        return self.file(png, "chart.png", "image/png", text(title) or say("Chart", "Graphique"))


if __name__ == "__main__":
    Chart().run()
