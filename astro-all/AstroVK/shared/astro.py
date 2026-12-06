# -*- coding: utf-8 -*-
"""Астродвижок.

Два уровня точности, выбираются автоматически:
  1) Swiss Ephemeris (pyswisseph) — эфемеридная точность (доли угловой секунды),
     истинный Лунный узел, ретроградность, точный Асцендент/MC. Работает на
     встроенной эфемериде Moshier — БЕЗ скачивания файлов эфемерид.
  2) Чистый Python (алгоритм Paul Schlyter) — запасной вариант, если
     pyswisseph не установлен. Точность ~1 угловой минуты для Солнечной системы.

Интерфейс одинаковый: natal_chart(...) -> {body: {lon, sign, deg, retro}}.
"""
import math
import logging

log = logging.getLogger("astrobot.astro")

RAD = math.pi / 180.0

SIGNS = [
    "Овен", "Телец", "Близнецы", "Рак", "Лев", "Дева",
    "Весы", "Скорпион", "Стрелец", "Козерог", "Водолей", "Рыбы",
]

PLANETS = ["sun", "moon", "mercury", "venus", "mars",
           "jupiter", "saturn", "uranus", "neptune", "pluto"]

# ---------------------------------------------------------------------------
# Swiss Ephemeris (предпочтительный путь)
# ---------------------------------------------------------------------------
try:
    import swisseph as swe  # pyswisseph
    _HAVE_SWE = True
except Exception:  # pragma: no cover
    swe = None
    _HAVE_SWE = False

_SWE_IDS = None
if _HAVE_SWE:
    try:
        swe.set_ephe_path(None)  # встроенная эфемерида, файлы не нужны
    except Exception:
        pass
    _SWE_IDS = {
        "sun": swe.SUN, "moon": swe.MOON, "mercury": swe.MERCURY,
        "venus": swe.VENUS, "mars": swe.MARS, "jupiter": swe.JUPITER,
        "saturn": swe.SATURN, "uranus": swe.URANUS, "neptune": swe.NEPTUNE,
        "pluto": swe.PLUTO,
    }


def have_ephemeris():
    """True, если доступна эфемеридная (Swiss) точность."""
    return _HAVE_SWE


def engine_name():
    return "Swiss Ephemeris" if _HAVE_SWE else "Schlyter (pure-python)"


def _rev(x):
    return x - math.floor(x / 360.0) * 360.0


def lon_to_sign(lon):
    idx = int(_rev(lon) // 30) % 12
    deg = _rev(lon) - idx * 30
    return SIGNS[idx], round(deg, 1)


def _entry(lon, retro=False):
    sign, deg = lon_to_sign(lon)
    return {"lon": round(_rev(lon), 4), "sign": sign, "deg": deg,
            "retro": bool(retro)}


def _swe_chart(year, month, day, hour, ut_offset, lat, lon_east):
    ut = hour - ut_offset
    jd = swe.julday(year, month, day, ut)  # Григорианский календарь, UT
    flag = swe.FLG_MOSEPH | swe.FLG_SPEED  # Moshier: без файлов эфемерид
    chart = {}
    for name, ipl in _SWE_IDS.items():
        xx, _ret = swe.calc_ut(jd, ipl, flag)
        chart[name] = _entry(xx[0], retro=(len(xx) > 3 and xx[3] < 0))
    # Истинный Лунный узел: Раху = восходящий, Кету = нисходящий
    nx, _ = swe.calc_ut(jd, swe.TRUE_NODE, flag)
    node = _rev(nx[0])
    chart["rahu"] = _entry(node, retro=True)  # узел почти всегда ретрограден
    chart["ketu"] = _entry(node + 180.0, retro=True)
    # Лилит (Чёрная Луна, средняя апогея орбиты Луны) — аналитически
    try:
        lx, _ = swe.calc_ut(jd, swe.MEAN_APOG, flag)
        chart["lilith"] = _entry(lx[0])
    except Exception as e:
        log.warning("swe lilith failed: %s", e)
    # Хирон — только если доступен файл эфемериды астероидов (seas_*.se1).
    # На встроенной (Moshier) эфемериде недоступен — тогда просто пропускаем.
    try:
        chx = swe.calc_ut(jd, swe.CHIRON, flag)[0]
        chart["chiron"] = _entry(chx[0], retro=(len(chx) > 3 and chx[3] < 0))
    except Exception:
        pass
    # Асцендент / MC / Вертекс по точным формулам (нужны координаты)
    if lat is not None and lon_east is not None:
        try:
            cusps, ascmc = swe.houses_ex(jd, lat, lon_east, b"W")  # whole-sign
            chart["asc"] = _entry(ascmc[0])
            chart["mc"] = _entry(ascmc[1])
            chart["vertex"] = _entry(ascmc[3])  # Вертекс
        except Exception as e:
            log.warning("swe.houses failed: %s", e)
    _add_part_of_fortune(chart)
    return chart


# ---------------------------------------------------------------------------
# Чистый Python — запасной движок (Paul Schlyter)
# ---------------------------------------------------------------------------
def sind(x):
    return math.sin(x * RAD)


def cosd(x):
    return math.cos(x * RAD)


def tand(x):
    return math.tan(x * RAD)


def atan2d(y, x):
    return math.atan2(y, x) / RAD


def asind(x):
    return math.asin(x) / RAD


def day_number(year, month, day, ut_hours):
    d = (367 * year
         - 7 * (year + (month + 9) // 12) // 4
         + 275 * month // 9
         + day - 730530)
    return d + ut_hours / 24.0


def _ecl_obliquity(d):
    return 23.4393 - 3.563e-7 * d


def _solve_kepler(M, e):
    M = _rev(M)
    E = M + (180.0 / math.pi) * e * sind(M) * (1 + e * cosd(M))
    for _ in range(8):
        dE = (E - (180.0 / math.pi) * e * sind(E) - M) / (1 - e * cosd(E))
        E -= dE
        if abs(dE) < 1e-6:
            break
    return E


def _helio_xyz(N, i, w, a, e, M):
    E = _solve_kepler(M, e)
    xv = a * (cosd(E) - e)
    yv = a * math.sqrt(1 - e * e) * sind(E)
    v = atan2d(yv, xv)
    r = math.sqrt(xv * xv + yv * yv)
    lon = v + w
    xh = r * (cosd(N) * cosd(lon) - sind(N) * sind(lon) * cosd(i))
    yh = r * (sind(N) * cosd(lon) + cosd(N) * sind(lon) * cosd(i))
    zh = r * (sind(lon) * sind(i))
    return xh, yh, zh, r, v


def _sun(d):
    w = 282.9404 + 4.70935e-5 * d
    e = 0.016709 - 1.151e-9 * d
    M = _rev(356.0470 + 0.9856002585 * d)
    E = _solve_kepler(M, e)
    xv = cosd(E) - e
    yv = math.sqrt(1 - e * e) * sind(E)
    v = atan2d(yv, xv)
    r = math.sqrt(xv * xv + yv * yv)
    lon = _rev(v + w)
    xs = r * cosd(lon)
    ys = r * sind(lon)
    return lon, r, xs, ys, M, w


def _moon(d):
    N = 125.1228 - 0.0529538083 * d
    i = 5.1454
    w = 318.0634 + 0.1643573223 * d
    a = 60.2666
    e = 0.054900
    M = _rev(115.3654 + 13.0649929509 * d)
    xh, yh, zh, r, v = _helio_xyz(N, i, w, a, e, M)
    lon = atan2d(yh, xh)
    _sun_lon, _r, _xs, _ys, Ms, ws = _sun(d)
    Ls = _rev(Ms + ws)
    Lm = _rev(N + w + M)
    Mm = M
    D = _rev(Lm - Ls)
    F = _rev(Lm - N)
    lon += (-1.274 * sind(Mm - 2 * D)
            + 0.658 * sind(2 * D)
            - 0.186 * sind(Ms)
            - 0.059 * sind(2 * Mm - 2 * D)
            - 0.057 * sind(Mm - 2 * D + Ms)
            + 0.053 * sind(Mm + 2 * D)
            + 0.046 * sind(2 * D - Ms)
            + 0.041 * sind(Mm - Ms)
            - 0.035 * sind(D)
            - 0.031 * sind(Mm + Ms)
            - 0.015 * sind(2 * F - 2 * D)
            + 0.011 * sind(Mm - 4 * D))
    return _rev(lon)


_ELEMENTS = {
    "mercury": lambda d: (48.3313 + 3.24587e-5 * d, 7.0047 + 5.00e-8 * d,
                          29.1241 + 1.01444e-5 * d, 0.387098,
                          0.205635 + 5.59e-10 * d, _rev(168.6562 + 4.0923344368 * d)),
    "venus": lambda d: (76.6799 + 2.46590e-5 * d, 3.3946 + 2.75e-8 * d,
                        54.8910 + 1.38374e-5 * d, 0.723330,
                        0.006773 - 1.302e-9 * d, _rev(48.0052 + 1.6021302244 * d)),
    "mars": lambda d: (49.5574 + 2.11081e-5 * d, 1.8497 - 1.78e-8 * d,
                       286.5016 + 2.92961e-5 * d, 1.523688,
                       0.093405 + 2.516e-9 * d, _rev(18.6021 + 0.5240207766 * d)),
    "jupiter": lambda d: (100.4542 + 2.76854e-5 * d, 1.3030 - 1.557e-7 * d,
                          273.8777 + 1.64505e-5 * d, 5.20256,
                          0.048498 + 4.469e-9 * d, _rev(19.8950 + 0.0830853001 * d)),
    "saturn": lambda d: (113.6634 + 2.38980e-5 * d, 2.4886 - 1.081e-7 * d,
                         339.3939 + 2.97661e-5 * d, 9.55475,
                         0.055546 - 9.499e-9 * d, _rev(316.9670 + 0.0334442282 * d)),
    "uranus": lambda d: (74.0005 + 1.3978e-5 * d, 0.7733 + 1.9e-8 * d,
                         96.6612 + 3.0565e-5 * d, 19.18171 - 1.55e-8 * d,
                         0.047318 + 7.45e-9 * d, _rev(142.5905 + 0.011725806 * d)),
    "neptune": lambda d: (131.7806 + 3.0173e-5 * d, 1.7700 - 2.55e-7 * d,
                          272.8461 - 6.027e-6 * d, 30.05826 + 3.313e-8 * d,
                          0.008606 + 2.15e-9 * d, _rev(260.2471 + 0.005995147 * d)),
}


def _planet(name, d, xs, ys):
    N, i, w, a, e, M = _ELEMENTS[name](d)
    xh, yh, zh, r, v = _helio_xyz(N, i, w, a, e, M)
    xg = xh + xs
    yg = yh + ys
    lon = _rev(atan2d(yg, xg))
    Mj = _ELEMENTS["jupiter"](d)[5]
    Msa = _ELEMENTS["saturn"](d)[5]
    Mu = _ELEMENTS["uranus"](d)[5]
    pert = 0.0
    if name == "jupiter":
        pert = (-0.332 * sind(2 * Mj - 5 * Msa - 67.6)
                - 0.056 * sind(2 * Mj - 2 * Msa + 21)
                + 0.042 * sind(3 * Mj - 5 * Msa + 21)
                - 0.036 * sind(Mj - 2 * Msa)
                + 0.022 * cosd(Mj - Msa)
                + 0.023 * sind(2 * Mj - 3 * Msa + 52)
                - 0.016 * sind(Mj - 5 * Msa - 69))
    elif name == "saturn":
        pert = (0.812 * sind(2 * Mj - 5 * Msa - 67.6)
                - 0.229 * cosd(2 * Mj - 4 * Msa - 2)
                + 0.119 * sind(Mj - 2 * Msa - 3)
                + 0.046 * sind(2 * Mj - 6 * Msa - 69)
                + 0.014 * sind(Mj - 3 * Msa + 32))
    elif name == "uranus":
        pert = (0.040 * sind(Msa - 2 * Mu + 6)
                + 0.035 * sind(Msa - 3 * Mu + 33)
                - 0.015 * sind(Mj - Mu + 20))
    return _rev(lon + pert)


def _pluto(d, xs, ys):
    S = 50.03 + 0.033459652 * d
    P = 238.95 + 0.003968789 * d
    lon = (238.9508 + 0.00400703 * d
           - 19.799 * sind(P) + 19.848 * cosd(P)
           + 0.897 * sind(2 * P) - 4.956 * cosd(2 * P)
           + 0.610 * sind(3 * P) + 1.211 * cosd(3 * P)
           - 0.341 * sind(4 * P) - 0.190 * cosd(4 * P)
           + 0.128 * sind(5 * P) - 0.034 * cosd(5 * P)
           - 0.038 * sind(6 * P) + 0.031 * cosd(6 * P)
           + 0.020 * sind(S - P) - 0.010 * cosd(S - P))
    xh = 40.72 * cosd(lon)
    yh = 40.72 * sind(lon)
    return _rev(lon)


def _moon_node(d):
    """Долгота восходящего узла Луны (Раху, Северный узел)."""
    return _rev(125.1228 - 0.0529538083 * d)


def _ascendant(d, ut_hours, lat, lon_east):
    sun_lon, r, xs, ys, Ms, ws = _sun(d)
    Ls = _rev(Ms + ws)
    gmst0 = Ls / 15.0 + 12.0
    lst = (gmst0 + ut_hours + lon_east / 15.0) * 15.0
    ecl = _ecl_obliquity(d)
    ramc = _rev(lst)
    y = -cosd(ramc)
    x = sind(ramc) * cosd(ecl) + tand(lat) * sind(ecl)
    asc = _rev(atan2d(y, x))
    if asc < 180:
        asc += 180
    else:
        asc -= 180
    return _rev(asc)


def _raw_positions(d):
    """Геоцентрические долготы всех тел на момент d (без Асцендента)."""
    sun_lon, r, xs, ys, Ms, ws = _sun(d)
    raw = {"sun": sun_lon, "moon": _moon(d)}
    for name in _ELEMENTS:
        raw[name] = _planet(name, d, xs, ys)
    raw["pluto"] = _pluto(d, xs, ys)
    node = _moon_node(d)
    raw["rahu"] = node
    raw["ketu"] = _rev(node + 180.0)
    _mN = 125.1228 - 0.0529538083 * d
    _mw = 318.0634 + 0.1643573223 * d
    raw["lilith"] = _rev(_mN + _mw + 180.0)
    return raw


# АУДИТ-ФИКС 1.10a: какие тела могут быть ретроградными
# (Солнце и Луна — никогда; узлы/Лилит не помечаем ℕ в UI).
_RETRO_BODIES = set(_ELEMENTS) | {"pluto"}


def _schlyter_chart(year, month, day, hour, ut_offset, lat, lon_east):
    ut = hour - ut_offset
    d = day_number(year, month, day, ut)
    raw = _raw_positions(d)
    # АУДИТ-ФИКС 1.10a: ретроградность определяем по знаку движения
    # долготы (вторая выборка через +1 день). Без этого на fallback-движке
    # ни одна планета не помечалась ℕ.
    retro = {}
    try:
        raw2 = _raw_positions(d + 1.0)
        for name in _RETRO_BODIES:
            if name in raw and name in raw2:
                delta = ((raw2[name] - raw[name] + 180.0) % 360.0) - 180.0
                retro[name] = delta < 0
    except Exception:
        retro = {}
    if lat is not None and lon_east is not None:
        raw["asc"] = _ascendant(d, ut, lat, lon_east)
    chart = {body: _entry(lon, retro.get(body, False)) for body, lon in raw.items()}
    _add_part_of_fortune(chart)
    return chart


def _add_part_of_fortune(chart):
    """Парс Фортуны (Колесо Фортуны). Днём: Asc + Луна − Солнце,
    ночью: Asc + Солнце − Луна. Считается только при известном
    времени рождения (есть Асцендент)."""
    asc = chart.get("asc")
    sun = chart.get("sun")
    moon = chart.get("moon")
    if not (asc and sun and moon):
        return
    asc_l, sun_l, moon_l = asc["lon"], sun["lon"], moon["lon"]
    # День, если Солнце выше горизонта (дома 7–12): (Солнце − Asc) mod 360 ≥ 180
    day = ((sun_l - asc_l) % 360.0) >= 180.0
    pof = (asc_l + moon_l - sun_l) if day else (asc_l + sun_l - moon_l)
    chart["fortune"] = _entry(_rev(pof))


# ---------------------------------------------------------------------------
# Публичный интерфейс
# ---------------------------------------------------------------------------
def natal_chart(year, month, day, hour=12.0, ut_offset=0.0,
                lat=None, lon_east=None):
    """Карта на момент рождения. Возвращает {body: {lon, sign, deg, retro}}.

    Использует Swiss Ephemeris, если доступен; иначе — чистый Python.
    """
    if _HAVE_SWE:
        try:
            return _swe_chart(year, month, day, hour, ut_offset, lat, lon_east)
        except Exception as e:  # на всякий случай — не падаем
            log.warning("swe chart failed, fallback to schlyter: %s", e)
    return _schlyter_chart(year, month, day, hour, ut_offset, lat, lon_east)
