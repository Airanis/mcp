"""Weather: now and day by day up to 16 days, for a town (Open-Meteo: free, no key).
`python -m airanis_servers.weather` (WEATHER_MCP_PORT, default 8412)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated

from airanis_mcp import McpService, tool

from .common import LANG, client, words

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
MAX_DAYS = 16

WMO = {
    "en": {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
           51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "freezing drizzle", 57: "dense freezing drizzle",
           61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain",
           71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
           82: "heavy showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorm",
           96: "thunderstorm with hail", 99: "violent thunderstorm with hail"},
    "fr": {0: "ciel dégagé", 1: "plutôt dégagé", 2: "partiellement nuageux", 3: "couvert", 45: "brouillard",
           48: "brouillard givrant", 51: "bruine légère", 53: "bruine", 55: "bruine dense", 56: "bruine verglaçante",
           57: "bruine verglaçante dense", 61: "pluie faible", 63: "pluie", 65: "forte pluie", 66: "pluie verglaçante",
           67: "forte pluie verglaçante", 71: "neige faible", 73: "neige", 75: "forte neige", 77: "grains de neige",
           80: "averses faibles", 81: "averses", 82: "fortes averses", 85: "averses de neige",
           86: "fortes averses de neige", 95: "orage", 96: "orage avec grêle", 99: "orage violent avec grêle"},
}
DAYS = {"en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        "fr": ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]}
MONTHS = {"en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                 "November", "December"],
          "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                 "novembre", "décembre"]}


def spelled(d: date) -> str:
    """The date in words: with "Thu 15/10" the model recomputed the weekday, and got it wrong."""
    return f"{words(DAYS)[d.weekday()]} {d.day} {words(MONTHS)[d.month - 1]} {d.year}"


def place_of(results: list[dict], country: str) -> dict | None:
    """The place meant: among homonyms, the one in [country] if given, then the most populated (the geocoder may
    list a hamlet before the town)."""
    if country:
        c = country.lower()
        results = [r for r in results if c in f"{r.get('country', '')} {r.get('country_code', '')} {r.get('admin1', '')}".lower()] or results
    return max(results, key=lambda r: r.get("population") or 0) if results else None


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


class Weather(McpService):
    name = "weather"
    instructions = "Weather forecasts (Open-Meteo). Use it for the weather, the temperature, rain…"
    port = 8412

    @tool(readonly=True)
    def get_weather(self, city: Annotated[str, "Town, with its country when ambiguous (e.g. 'Paris', 'Saint-Claude, France')"],
                    start_date: Annotated[str, "First day wanted, YYYY-MM-DD (default: today)"] = "",
                    end_date: Annotated[str, "Last day wanted, YYYY-MM-DD (default: start_date + 2 days)"] = "") -> str:
        """Current weather and day-by-day forecast (up to 16 days) for a town. Without dates: today and the next two days."""
        name, _, country = (city or "").partition(",")
        if not name.strip():
            return "Missing town."
        with client(15, follow_redirects=True) as http:
            found = http.get(GEOCODING_URL, params={"name": name.strip(), "count": 10, "language": LANG}).json()
            place = place_of(found.get("results") or [], country.strip())
            if place is None:
                return f"Town not found: {city}"
            today = date.today()
            last = today + timedelta(days=MAX_DAYS - 1)
            start = _day(start_date) or today
            end = _day(end_date) or start + timedelta(days=2)
            start, end = min(start, end), max(start, end)
            if start > last:
                return f"No forecast after {last.isoformat()} (16 days): {start.isoformat()} is too far."
            start, end = max(start, today), min(end, last)
            data = http.get(FORECAST_URL, params={
                "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto",
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_min,temperature_2m_max,precipitation_sum,"
                         "precipitation_probability_max,wind_speed_10m_max",
                "start_date": start.isoformat(), "end_date": end.isoformat()}).json()
        sky = words(WMO)
        label = ", ".join(x for x in (place.get("name"), place.get("admin2") or place.get("admin1"), place.get("country")) if x)
        lines = [f"Weather in {label} (Open-Meteo):"]
        cur = data.get("current") or {}
        if start == today and cur:
            lines.append(f"- Now: {cur.get('temperature_2m')}°C (feels like {cur.get('apparent_temperature')}°C), "
                         f"{sky.get(cur.get('weather_code'), '?')}, humidity {cur.get('relative_humidity_2m')}%, "
                         f"wind {cur.get('wind_speed_10m')} km/h.")
        daily = data.get("daily") or {}
        for i, day in enumerate(daily.get("time") or []):
            prob = (daily.get("precipitation_probability_max") or [None] * (i + 1))[i]
            lines.append(f"- {spelled(date.fromisoformat(day))}: {sky.get(daily['weather_code'][i], '?')}, "
                         f"{daily['temperature_2m_min'][i]}–{daily['temperature_2m_max'][i]}°C, "
                         f"rain {daily['precipitation_sum'][i]} mm" + (f" ({prob}% chance)" if prob is not None else "")
                         + f", wind up to {daily['wind_speed_10m_max'][i]} km/h.")
        return "\n".join(lines)


if __name__ == "__main__":
    Weather().run()
