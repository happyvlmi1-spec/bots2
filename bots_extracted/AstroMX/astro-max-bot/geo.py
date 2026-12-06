# -*- coding: utf-8 -*-
"""Геокодинг любого города мира + точный часовой пояс на дату рождения.

Источник: Open-Meteo Geocoding API — бесплатный, без ключа, весь мир.
Сдвиг от UTC считается через zoneinfo с учётом летнего времени и исторических реформ.
"""
import datetime
import logging

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

import cities

log = logging.getLogger("astrobot.geo")
GEO_URL = "https://" + "geocoding-api.open-meteo.com/v1/search"


def offset_hours(tz_name, year, month, day, hour, minute=0):
    """Точный сдвиг от UTC в часах на момент рождения (учитывает DST/реформы)."""
    if not tz_name or ZoneInfo is None:
        return None
    try:
        dt = datetime.datetime(year, month, day, int(hour),
                               int(minute), tzinfo=ZoneInfo(tz_name))
        off = dt.utcoffset()
        if off is None:
            return None
        return off.total_seconds() / 3600.0
    except Exception as e:
        log.warning("offset_hours failed for %s: %s", tz_name, e)
        return None


def _offline(name):
    found = cities.lookup(name)
    if not found:
        return None
    lat, lon, tz = found
    return {"lat": lat, "lon": lon, "tz": tz, "label": name.title(),
            "source": "offline"}


async def geocode(name):
    """Возвращает {lat, lon, tz, label} или None.
    Сначала пробует онлайн (весь мир), потом офлайн-справочник."""
    if not name or not name.strip():
        return None
    online = await _geocode_online(name.strip())
    if online:
        return online
    return _offline(name)


async def _geocode_online(name):
    try:
        import httpx
    except ImportError:
        return None
    params = {"name": name, "count": 1, "language": "ru", "format": "json"}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(GEO_URL, params=params)
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        log.warning("geocode online failed: %s", e)
        return None
    results = data.get("results") or []
    if not results:
        return None
    top = results[0]
    label_parts = [top.get("name", name)]
    if top.get("admin1"):
        label_parts.append(top["admin1"])
    if top.get("country"):
        label_parts.append(top["country"])
    return {
        "lat": float(top["latitude"]),
        "lon": float(top["longitude"]),
        "tz": top.get("timezone") or "UTC",
        "label": ", ".join(label_parts),
        "source": "online",
    }
