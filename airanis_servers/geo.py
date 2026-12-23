"""Geographic calculations: distance, bearing, destination, midpoint, alignment, intersection, the sun's position.
Nothing leaves the server. `python -m airanis_servers.geo` (GEO_MCP_PORT, default 8411)."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Annotated

from airanis_mcp import McpService, tool

R_EARTH = 6371.0  # km
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]

Points = Annotated[list[list[float]], "Points as [[lat, lon], …] in decimal degrees"]


def haversine(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(math.sqrt(min(a, 1.0)))


def bearing(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def destination(lat, lon, bearing_deg, dist_km) -> tuple[float, float]:
    d, t = dist_km / R_EARTH, math.radians(bearing_deg)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(t))
    l2 = l1 + math.atan2(math.sin(t) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def midpoint(points) -> tuple[float, float]:
    x = y = z = 0.0
    for lat, lon in points:
        p, l = math.radians(lat), math.radians(lon)
        x += math.cos(p) * math.cos(l); y += math.cos(p) * math.sin(l); z += math.sin(p)
    n = len(points)
    x, y, z = x / n, y / n, z / n
    return math.degrees(math.atan2(z, math.sqrt(x * x + y * y))), math.degrees(math.atan2(y, x))


def alignment_r2(points) -> float:
    """How well points lie on one line (1 = perfectly), on a local flat projection."""
    cos_lat = math.cos(math.radians(sum(p[0] for p in points) / len(points)))
    xs = [p[1] * cos_lat for p in points]
    ys = [p[0] for p in points]
    xm, ym = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - xm) ** 2 for x in xs)
    syy = sum((y - ym) ** 2 for y in ys)
    sxy = sum((x - xm) * (y - ym) for x, y in zip(xs, ys))
    total = sxx + syy
    if total < 1e-12:
        return 1.0
    angle = 0.5 * math.atan2(2 * sxy, sxx - syy)
    perp = sum(((x - xm) * math.sin(angle) - (y - ym) * math.cos(angle)) ** 2 for x, y in zip(xs, ys))
    return 1.0 - perp / total


def intersection(a1, a2, b1, b2):
    """Where line a1-a2 crosses line b1-b2 (flat approximation); None when parallel."""
    (y1, x1), (y2, x2), (y3, x3), (y4, x4) = a1, a2, b1, b2
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(den) < 1e-10:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    return y1 + t * (y2 - y1), x1 + t * (x2 - x1)


def sun(lat, lon, when: datetime) -> tuple[float, float]:
    """Azimuth and elevation of the sun (NOAA formulas, about 0.5° accuracy)."""
    jd = when.timestamp() / 86400 + 2440587.5
    t = (jd - 2451545.0) / 36525
    l0 = (280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360
    m = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = (math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t)) + math.sin(2 * m) * (0.019993 - 0.000101 * t)
         + math.sin(3 * m) * 0.000289)
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    decl = math.asin(math.sin(eps) * math.sin(lam))
    y = math.tan(eps / 2) ** 2
    l0r = math.radians(l0)
    eq_time = 4 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(m) + 4 * e * y * math.sin(m) * math.cos(2 * l0r)
                               - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * m))
    utc_min = when.hour * 60 + when.minute + when.second / 60
    ha = math.radians(((utc_min + eq_time + 4 * lon) / 4) - 180)
    phi = math.radians(lat)
    cos_zen = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    zen = math.acos(max(-1.0, min(1.0, cos_zen)))
    az = math.degrees(math.atan2(math.sin(ha), math.cos(ha) * math.sin(phi) - math.tan(decl) * math.cos(phi))) + 180
    return az % 360, 90 - math.degrees(zen)


def compass(deg: float) -> str:
    return COMPASS[round(deg / 22.5) % 16]


def _pairs(points) -> list[tuple[float, float]]:
    out = [(float(p[0]), float(p[1])) for p in points or [] if len(p) >= 2]
    if len(out) < 2:
        raise ValueError("at least 2 points [lat, lon] are needed")
    return out


class Geo(McpService):
    name = "geo"
    instructions = "Geographic calculations from coordinates (decimal degrees). Never guess coordinates."
    port = 8411

    @tool(readonly=True)
    def distance(self, lat1: float, lon1: float, lat2: float, lon2: float) -> str:
        """Distance in km between two points, with the bearing each way."""
        d, b = haversine(lat1, lon1, lat2, lon2), bearing(lat1, lon1, lat2, lon2)
        return (f"Distance: {d:.3f} km ({d * 1000:.0f} m). Bearing A→B: {b:.1f}° ({compass(b)}); "
                f"B→A: {(b + 180) % 360:.1f}° ({compass((b + 180) % 360)}).")

    @tool(readonly=True)
    def bearing(self, lat1: float, lon1: float, lat2: float, lon2: float) -> str:
        """Bearing (degrees from north) from point A to point B."""
        b = bearing(lat1, lon1, lat2, lon2)
        return f"Bearing A→B: {b:.2f}° ({compass(b)}); B→A: {(b + 180) % 360:.2f}° ({compass((b + 180) % 360)})."

    @tool(readonly=True)
    def destination_point(self, lat: float, lon: float,
                          bearing_deg: Annotated[float, "Bearing in degrees (0 north, 90 east, 180 south, 270 west)"],
                          dist_km: Annotated[float, "Distance in kilometres"]) -> str:
        """The point reached from a place by following a bearing over a distance."""
        p = destination(lat, lon, bearing_deg, dist_km)
        return f"Destination: {p[0]:.6f}, {p[1]:.6f} (from {lat:.6f}, {lon:.6f}, {bearing_deg:.1f}° over {dist_km:.3f} km)."

    @tool(readonly=True)
    def midpoint(self, points: Points) -> str:
        """Geographic centre (spherical midpoint) of several points."""
        lat, lon = midpoint(_pairs(points))
        return f"Midpoint of {len(points)} points: {lat:.6f}, {lon:.6f}."

    @tool(readonly=True)
    def alignment(self, points: Points) -> str:
        """How well points lie on one line: R² score, 1.0 = perfectly aligned."""
        r2 = alignment_r2(_pairs(points))
        return f"Alignment R²: {r2:.6f} ({r2 * 100:.3f} %)."

    @tool(readonly=True)
    def line_intersection(self, lat1: float, lon1: float, lat2: float, lon2: float,
                          lat3: float, lon3: float, lat4: float, lon4: float) -> str:
        """Where the line through points 1-2 crosses the line through points 3-4 (flat approximation, under 500 km)."""
        found = intersection((lat1, lon1), (lat2, lon2), (lat3, lon3), (lat4, lon4))
        return "The lines are parallel." if found is None else f"Intersection: {found[0]:.6f}, {found[1]:.6f}."

    @tool(readonly=True)
    def solar_azimuth(self, lat: float, lon: float,
                      datetime_utc: Annotated[str, "UTC date and time, ISO 8601 (e.g. 2026-06-21T12:00:00); empty: now"] = "") -> str:
        """Azimuth and elevation of the sun at a place and time."""
        when = datetime.fromisoformat(datetime_utc) if datetime_utc else datetime.now(timezone.utc)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        az, el = sun(lat, lon, when.astimezone(timezone.utc))
        return (f"Sun azimuth: {az:.2f}° ({compass(az)}), elevation {el:.2f}° "
                f"({'above' if el > 0 else 'below'} the horizon), {when.isoformat(timespec='minutes')}.")


if __name__ == "__main__":
    Geo().run()
