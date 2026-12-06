# -*- coding: utf-8 -*-
"""Логика: натальная карта, синастрия, ежедневные транзиты.

Всё строится на реальных положениях планет: знаки, градусы, дома,
аспекты и точные орбы. Текст собирается из этих фактов.
"""
import datetime
import astro
import content
import interpret

MEANINGFUL = ["sun", "moon", "mercury", "venus", "mars",
              "jupiter", "saturn", "pluto"]
TONE_MULT = {"гармония": 1.0, "слияние": 0.85,
             "полярность": 0.55, "напряжение": 0.45}
TONE_SIGNED = {"гармония": 1.0, "слияние": 0.7,
               "полярность": -0.5, "напряжение": -0.7}
HARMONIOUS = ("гармония", "слияние")


def _angle(a, b):
    diff = abs(a - b) % 360
    if diff > 180:
        diff = 360 - diff
    return diff


def _aspect_max_orb(name):
    for nm, angle, orb, tone in content.ASPECTS:
        if nm == name:
            return orb
    return 8


def find_aspect(lon_a, lon_b):
    """Возвращает (имя, тон, орб_от_точного) или None."""
    d = _angle(lon_a, lon_b)
    best = None
    for name, angle, orb, tone in content.ASPECTS:
        delta = abs(d - angle)
        if delta <= orb:
            if best is None or delta < best[3]:
                best = (name, tone, orb, delta)
    if best:
        return best[0], best[1], round(best[3], 1)
    return None


def _sign_index(sign):
    try:
        return astro.SIGNS.index(sign)
    except ValueError:
        return None


def house_of(chart, planet):
    """Дом по системе целых знаков (требует Асцендент)."""
    if "asc" not in chart:
        return None
    ai = _sign_index(chart["asc"]["sign"])
    pi = _sign_index(chart[planet]["sign"])
    if ai is None or pi is None:
        return None
    return ((pi - ai) % 12) + 1


def _num(value, default=None):
    """Безопасно приводит значение (вкл. строки из БД) к float."""
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


_CHART_CACHE = {}
_CHART_CACHE_ORDER = []


def _birth_key(birth):
    try:
        def r(v, d, nd=5):
            x = _num(v, d)
            return None if x is None else round(x, nd)
        return (
            int(_num(birth["year"], 0)), int(_num(birth.get("month"), 1)),
            int(_num(birth.get("day"), 1)), r(birth.get("hour"), 12.0, 4),
            r(birth.get("ut_offset"), 0.0, 4),
            r(birth.get("lat"), None), r(birth.get("lon"), None),
            bool(birth.get("time_known", True)),
        )
    except Exception:
        return None


def build_chart(birth):
    """birth: dict с year, month, day, hour, ut_offset, lat, lon.

    Значения могут прийти строками из SQLite — приводим к числам.
    Натальная карта зависит только от данных рождения — кэшируем,
    чтобы не пересчитывать при каждом нажатии (натал → транзиты → соляр)."""
    key = _birth_key(birth)
    if key is not None and key in _CHART_CACHE:
        return _CHART_CACHE[key]
    chart = astro.natal_chart(
        int(_num(birth["year"], 0)),
        int(_num(birth["month"], 1)),
        int(_num(birth["day"], 1)),
        hour=_num(birth.get("hour"), 12.0),
        ut_offset=_num(birth.get("ut_offset"), 0.0),
        lat=_num(birth.get("lat")),
        lon_east=_num(birth.get("lon")),
    )
    # Асцендент и дома достоверны только при точном времени рождения.
    # Без точного времени убираем asc/mc, чтобы нигде не показать их как факт.
    if not bool(birth.get("time_known", True)):
        chart.pop("asc", None)
        chart.pop("mc", None)
        chart["asc_reason"] = "time"
    elif "asc" not in chart:
        chart["asc_reason"] = "coords"
    if key is not None:
        _CHART_CACHE[key] = chart
        _CHART_CACHE_ORDER.append(key)
        if len(_CHART_CACHE_ORDER) > 512:
            _CHART_CACHE.pop(_CHART_CACHE_ORDER.pop(0), None)
    return chart


def asc_unavailable_note(chart):
    """Единообразная пометка об отсутствии Асцендента/домов."""
    if chart.get("asc_reason") == "time":
        return ("↑ Асцендент недоступен — уточни точное время рождения "
                "(/edit), и я добавлю Асцендент и дома.")
    return ("↑ Асцендент недоступен — не хватает города/координат рождения "
            "(/edit), без них не строю Асцендент и дома.")


def internal_aspects(chart):
    """Аспекты между планетами внутри карты. (па,пб,имя,тон,орб)."""
    res = []
    for i in range(len(MEANINGFUL)):
        for j in range(i + 1, len(MEANINGFUL)):
            pa, pb = MEANINGFUL[i], MEANINGFUL[j]
            asp = find_aspect(chart[pa]["lon"], chart[pb]["lon"])
            if asp:
                res.append((pa, pb, asp[0], asp[1], asp[2]))
    # сначала самые точные
    res.sort(key=lambda x: x[4])
    return res


def _bar(pct, width=10):
    filled = int(round(pct / 100.0 * width))
    filled = max(0, min(width, filled))
    return "▓" * filled + "░" * (width - filled)


def _planet_line(chart, p, with_house=True):
    c = chart[p]
    em = content.PLANET_EMOJI.get(p, "•")
    nm = content.PLANET_RU.get(p, p)
    txt = content.planet_in_sign_text(p, c["sign"])
    line = f"{em} {nm} — {c['sign']} {c['deg']}°: {txt}"
    if with_house:
        h = house_of(chart, p)
        if h:
            line += f". Сфера ({h}-й дом): {content.house_text(h)}"
    return line


def natal_positions_text(chart):
    """ВСЕ положения планет по знакам — чистая математика, без трактовок.
    Завлекающую (продающую) часть даёт ИИ отдельно (ai.natal_teaser)."""
    order = ["sun", "moon", "mercury", "venus", "mars", "jupiter",
             "saturn", "uranus", "neptune", "pluto"]
    lines = ["🌌 Твоя натальная карта — положения всех планет:", ""]
    for p in order:
        if p not in chart:
            continue
        b = chart[p]
        em = content.PLANET_EMOJI.get(p, "•")
        nm = content.PLANET_RU.get(p, p)
        retro = " ℞" if b.get("retro") else ""
        lines.append(f"{em} {nm} — {b['sign']} {b['deg']}°{retro}")
    if chart.get("asc"):
        a = chart["asc"]
        lines.append(f"↑ Асцендент — {a['sign']} {a['deg']}°")
    if chart.get("mc"):
        mc = chart["mc"]
        lines.append(f"⛰️ MC (Середина неба) — {mc['sign']} {mc['deg']}°")
    if chart.get("rahu"):
        r = chart["rahu"]
        lines.append(f"☊ Северный узел — {r['sign']} {r['deg']}°")
    asps = internal_aspects(chart)
    if asps:
        lines.append("")
        lines.append("🔗 Ключевые аспекты (точные углы между планетами):")
        for pa, pb, name, tone, orb in asps[:8]:
            em = content.ASPECT_EMOJI.get(tone, "•")
            stg = content.aspect_strength(orb)
            lines.append(f"{em} {content.PLANET_RU[pa]} {name.lower()} "
                         f"{content.PLANET_RU[pb]} ({stg}, орб {orb}°)")
    return "\n".join(lines)


def natal_summary(chart, full=False):
    """Текст натальной карты. full=False — фактический тизер (только математика,
    без шаблонных трактовок: завлекающую часть отдаёт ИИ)."""
    if not full:
        return natal_positions_text(chart)
    s = chart["sun"]
    m = chart["moon"]
    lines = []
    lines.append(f"☀️ Солнце — {s['sign']} {s['deg']}°")
    lines.append(content.sun_text(s["sign"]))
    lines.append("")
    lines.append(f"🌙 Луна — {m['sign']} {m['deg']}°")
    lines.append(content.moon_text(m["sign"]))
    if "asc" in chart:
        a = chart["asc"]
        lines.append("")
        lines.append(f"↑ Асцендент — {a['sign']} {a['deg']}°: первое впечатление, которое ты производишь.")
    else:
        lines.append("")
        lines.append(asc_unavailable_note(chart))

    # Полная карта
    order = ["mercury", "venus", "mars", "jupiter", "saturn",
             "uranus", "neptune", "pluto"]
    lines.append("")
    lines.append("——— Планеты по знакам и домам ———")
    # Солнце/Луна дома
    for p in ("sun", "moon"):
        h = house_of(chart, p)
        if h:
            lines.append(f"{content.PLANET_EMOJI[p]} {content.PLANET_RU[p]} "
                         f"— {h}-й дом: {content.house_text(h)}")
    for p in order:
        lines.append(_planet_line(chart, p))
    asps = internal_aspects(chart)
    if asps:
        lines.append("")
        lines.append("——— Аспекты (сила по точности) ———")
        for pa, pb, name, tone, orb in asps:
            em = content.ASPECT_EMOJI.get(tone, "•")
            meaning = content.aspect_meaning(pa, pb, tone)
            stg = content.aspect_strength(orb)
            lines.append(f"{em} {content.PLANET_RU[pa]} — {name} — "
                         f"{content.PLANET_RU[pb]} ({stg}, орб {orb}°): {meaning}")
    lines.append("")
    lines.append(content.DISCLAIMER)
    return "\n".join(lines)


# все тела для полного разбора аспектов (10 планет + узлы)
ASPECT_BODIES = ["sun", "moon", "mercury", "venus", "mars", "jupiter",
                 "saturn", "uranus", "neptune", "pluto", "rahu"]
ALL_PLANETS = ["sun", "moon", "mercury", "venus", "mars", "jupiter",
               "saturn", "uranus", "neptune", "pluto"]


def all_aspects(chart):
    """Все аспекты между всеми планетами (+ Раху). Сорт по точности."""
    res = []
    bodies = [b for b in ASPECT_BODIES if b in chart]
    for i in range(len(bodies)):
        for j in range(i + 1, len(bodies)):
            pa, pb = bodies[i], bodies[j]
            asp = find_aspect(chart[pa]["lon"], chart[pb]["lon"])
            if asp:
                res.append((pa, pb, asp[0], asp[1], asp[2]))
    res.sort(key=lambda x: x[4])
    return res


def element_balance(chart):
    """Распределение планет по стихиям и крестам."""
    elems = {"fire": 0, "earth": 0, "air": 0, "water": 0}
    mods = {"cardinal": 0, "fixed": 0, "mutable": 0}
    for p in ALL_PLANETS:
        if p not in chart:
            continue
        sign = chart[p]["sign"]
        el = content.sign_element(sign)
        md = content.sign_modality(sign)
        if el:
            elems[el] += 1
        if md:
            mods[md] += 1
    return elems, mods


def _full_planet_block(chart, p):
    return interpret.planet_block(chart, p, with_house=True, house_of=house_of)


def natal_pages(chart):
    """Полный разбор натальной карты — список сообщений (по разделам)."""
    pages = []
    has_asc = "asc" in chart

    # --- 1. Светила и Асцендент ---
    s, m = chart["sun"], chart["moon"]
    p1 = ["🌟 ПОЛНЫЙ РАЗБОР НАТАЛЬНОЙ КАРТЫ",
          "Часть 1/6 — Ядро личности", "",
          _full_planet_block(chart, "sun"), "",
          _full_planet_block(chart, "moon")]
    if has_asc:
        a = chart["asc"]
        p1 += ["", f"↑ Асцендент — {a['sign']} {a['deg']}°\n"
               f"Как тебя видят и как ты входишь в новые ситуации: "
               f"{content.SIGN_STYLE.get(a['sign'], '')}."]
    else:
        p1 += ["", asc_unavailable_note(chart)]
    triad = interpret.core_triad(chart)
    if triad:
        p1 += ["", "———", "", triad]
    pages.append("\n".join(p1))

    # --- 2. Планеты по знакам и домам ---
    order = ["mercury", "venus", "mars", "jupiter", "saturn",
             "uranus", "neptune", "pluto"]
    p2 = ["🪐 Часть 2/6 — Планеты по знакам и домам", ""]
    for p in order:
        p2.append(_full_planet_block(chart, p))
        p2.append("")
    pages.append("\n".join(p2).strip())

    # --- 3. Карта домов (если есть Асцендент) ---
    if has_asc:
        p3 = ["🏠 Часть 3/6 — Сферы жизни (дома)", "",
              "Какая планета в какой сфере жизни работает:", ""]
        for p in ALL_PLANETS:
            h = house_of(chart, p)
            if h:
                em = content.PLANET_EMOJI.get(p, "•")
                nm = content.PLANET_RU.get(p, p)
                p3.append(f"{em} {nm} → {content.planet_in_house_text(p, h)}.")
        pages.append("\n".join(p3))

    # --- 4. Лунные узлы Раху/Кету ---
    if "rahu" in chart and "ketu" in chart:
        r, k = chart["rahu"], chart["ketu"]
        p4 = ["☊ Часть 4/6 — Лунные узлы (кармическая ось)", "",
              f"☊ Раху (Северный узел) — {r['sign']} {r['deg']}°",
              f"Твоя точка роста этой жизни: {content.rahu_text(r['sign'])}.", "",
              f"☋ Кету (Южный узел) — {k['sign']} {k['deg']}°",
              f"Что уже дано и где зона комфорта: {content.ketu_text(k['sign'])}.", "",
              "💡 Смысл оси: опирайся на таланты Кету, но развивайся в сторону Раху — "
              "именно там твоё развитие."]
        h = house_of(chart, "rahu")
        if h:
            p4.append(f"🎯 Сфера роста (дом Раху): {content.house_text(h)}.")
        pages.append("\n".join(p4))

    # --- 5. Все аспекты ---
    asps = all_aspects(chart)
    p5 = [f"🔗 Часть 5/6 — Все аспекты ({len(asps)})", "",
          "Аспекты — это «диалоги» планет между собой. От самых точных к широким:", ""]
    for pa, pb, name, tone, orb in asps:
        p5.append(interpret.aspect_paragraph(pa, pb, name, tone, orb))
        p5.append("")
    if not asps:
        p5.append("Сильных аспектов в пределах орбов не найдено — редкая, «свободная» карта.")
    pages += _split_long("\n".join(p5).strip())

    # --- 6. Синтез: стихии, кресты, сильные стороны ---
    elems, mods = element_balance(chart)
    p6 = ["🧭 Часть 6/6 — Синтез личности", "",
          interpret.element_modality_text(elems, mods), "",
          "———", "",
          interpret.talents_and_growth(chart, asps), "",
          content.DISCLAIMER]
    pages.append("\n".join(p6))
    return pages


def chart_facts(chart):
    """Точные данные карты в текстовом виде — для передачи нейросети."""
    lines = []
    if "asc" in chart:
        a = chart["asc"]
        lines.append(f"Асцендент: {a['sign']} {a['deg']}°")
    elif chart.get("asc_reason") == "time":
        lines.append("Время рождения неизвестно — Асцендент и дома не определяются, не упоминай их как факт.")
    for p in ALL_PLANETS:
        if p not in chart:
            continue
        c = chart[p]
        nm = content.PLANET_RU.get(p, p)
        line = f"{nm}: {c['sign']} {c['deg']}°"
        h = house_of(chart, p)
        if h:
            line += f", {h}-й дом"
        lines.append(line)
    if "rahu" in chart and "ketu" in chart:
        r, k = chart["rahu"], chart["ketu"]
        lines.append(f"Раху (Северный узел): {r['sign']} {r['deg']}°")
        lines.append(f"Кету (Южный узел): {k['sign']} {k['deg']}°")
    asps = all_aspects(chart)
    lines.append("")
    lines.append("Аспекты (от точных к широким):")
    for pa, pb, name, tone, orb in asps:
        lines.append(f"  {content.PLANET_RU[pa]} — {name} — {content.PLANET_RU[pb]} "
                     f"(орб {orb}°, {tone})")
    elems, mods = element_balance(chart)
    lines.append("")
    lines.append("Стихии: " + ", ".join(
        f"{content.ELEMENT_RU[e]} {elems[e]}" for e in ("fire", "earth", "air", "water")))
    lines.append("Кресты: " + ", ".join(
        f"{content.MODALITY_RU[m]} {mods[m]}" for m in ("cardinal", "fixed", "mutable")))
    return "\n".join(lines)


def synastry_facts(syn, name_a, name_b):
    """Точные данные синастрии — для передачи нейросети."""
    lines = [f"Пара: {name_a} и {name_b}",
             f"Общая совместимость: {syn['overall']}%",
             f"Вердикт: {syn['verdict']}", "", "Сферы:"]
    for t, v in sorted(syn["themes"].items(), key=lambda x: -x[1]):
        ru = content.SYN_THEME_RU.get(t, t)
        lines.append(f"  {ru}: {v}%")
    lines.append("")
    lines.append("Межпланетные связи:")
    for h in syn["hits"]:
        pa, pb, name, tone, orb, weight, theme = h
        lines.append(f"  {content.PLANET_RU[pa]} ({name_a}) — {name} — "
                     f"{content.PLANET_RU[pb]} ({name_b}) (орб {orb}°, {tone})")
    return "\n".join(lines)


def _split_long(text, limit=3500):
    """Разбивает длинный текст по строкам под лимит Telegram."""
    if len(text) <= limit:
        return [text]
    out, buf = [], ""
    for line in text.split("\n"):
        # АУДИТ-ФИКС 1.9: строка длиннее лимита — режем жёстко.
        while len(line) > limit:
            if buf.strip():
                out.append(buf.rstrip())
                buf = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) + 1 > limit:
            out.append(buf.rstrip())
            buf = ""
        buf += line + "\n"
    if buf.strip():
        out.append(buf.rstrip())
    # АУДИТ-ФИКС 1.9: последний рубеж — ни одного чанка > limit.
    final = []
    for c in out:
        while len(c) > limit:
            final.append(c[:limit])
            c = c[limit:]
        if c:
            final.append(c)
    return final


def synastry(chart_a, chart_b):
    """Сравнение двух карт. Возвращает dict."""
    hits = []
    theme_pos = {t: 0.0 for t in content.SYN_THEMES}
    theme_neg = {t: 0.0 for t in content.SYN_THEMES}
    harmony = 0.0
    tension = 0.0
    for pa in MEANINGFUL:
        for pb in MEANINGFUL:
            asp = find_aspect(chart_a[pa]["lon"], chart_b[pb]["lon"])
            if not asp:
                continue
            name, tone, orb = asp
            theme_info = content.SYN_PAIR_THEME.get(frozenset((pa, pb)))
            if not theme_info:
                continue
            theme, weight = theme_info
            close = 1 - (orb / max(0.1, _aspect_max_orb(name)))
            strength = weight * (0.5 + 0.5 * close)
            contrib = TONE_SIGNED.get(tone, 0.0) * strength
            if contrib >= 0:
                harmony += contrib
                theme_pos[theme] += contrib
            else:
                tension += -contrib
                theme_neg[theme] += -contrib
            hits.append((pa, pb, name, tone, orb, weight, theme))
    net = (harmony - tension) / (harmony + tension + 6.0)
    overall = int(round(min(96, max(24, 60 + 38 * net))))
    themes = {}
    for t in content.SYN_THEMES:
        h, n = theme_pos[t], theme_neg[t]
        if h + n <= 0:
            themes[t] = 50
        else:
            tr = (h - n) / (h + n + 2.0)
            themes[t] = int(round(min(98, max(20, 60 + 38 * tr))))
    verdict = content.VERDICTS[-1][1]
    for thr, text in content.VERDICTS:
        if overall >= thr:
            verdict = text
            break
    hits.sort(key=lambda h: (0 if h[3] in HARMONIOUS else 1, h[4]))
    return {"overall": overall, "themes": themes, "hits": hits,
            "verdict": verdict}


def _hit_label(hit, name_a, name_b):
    pa, pb, name, tone, orb, weight, theme = hit
    return (f"{content.PLANET_RU[pa]} ({name_a}) {name.lower()} "
            f"{content.PLANET_RU[pb]} ({name_b})")


def synastry_teaser(syn, name_a="ты", name_b="партнёр"):
    o = syn["overall"]
    lines = [f"💞 Совместимость: {o}%  {_bar(o)}", syn["verdict"], ""]
    # топ-2 сферы
    top = sorted(syn["themes"].items(), key=lambda x: -x[1])[:2]
    for t, v in top:
        lines.append(f"{content.SYN_THEME_RU[t]}: {v}%  {_bar(v)}")
    lines.append("")
    lines.append("🔥 Конкретные факты из ваших карт:")
    harm = [h for h in syn["hits"] if h[3] in HARMONIOUS]
    tens = [h for h in syn["hits"] if h[3] not in HARMONIOUS]
    if harm:
        h = harm[0]
        meaning = content.aspect_meaning(h[0], h[1], h[3])
        lines.append(f"💚 {_hit_label(h, name_a, name_b)} (орб {h[4]}°): {meaning}")
    if len(harm) > 1:
        h = harm[1]
        meaning = content.aspect_meaning(h[0], h[1], h[3])
        lines.append(f"💚 {_hit_label(h, name_a, name_b)} (орб {h[4]}°): {meaning}")
    if tens:
        h = tens[0]
        lines.append(f"⚡ Есть и зона роста: {_hit_label(h, name_a, name_b)} — "
                     f"разберём в полном, как с этим жить.")
    lines.append("")
    lines.append(f"🔓 Полный разбор: все {len(syn['hits'])} связей, 6 сфер подробно "
                 f"и конкретные советы для этой пары.")
    return "\n".join(lines)


def synastry_full(syn, name_a="Партнёр 1", name_b="Партнёр 2"):
    o = syn["overall"]
    lines = [f"💞 {name_a} × {name_b}", f"Общая совместимость: {o}%  {_bar(o)}",
             syn["verdict"], "", "——— 6 сфер ———"]
    for t in content.SYN_THEMES:
        v = syn["themes"][t]
        lines.append(f"{content.SYN_THEME_RU[t]}: {v}%  {_bar(v)}")
    lines.append("")
    lines.append("——— Ключевые связи (точные аспекты) ———")
    for h in syn["hits"]:
        pa, pb, name, tone, orb, weight, theme = h
        em = content.ASPECT_EMOJI.get(tone, "•")
        meaning = content.aspect_meaning(pa, pb, tone)
        stg = content.aspect_strength(orb)
        lines.append(f"{em} {content.PLANET_RU[pa]} ({name_a}) — {name} — "
                     f"{content.PLANET_RU[pb]} ({name_b}) [{stg}, орб {orb}°]: {meaning}")
    lines.append("")
    lines.append(content.DISCLAIMER)
    return "\n".join(lines)


def daily_horoscope(natal_chart, when=None, full=False):
    """Персональный прогноз на день по транзитам к натальным планетам."""
    if when is None:
        when = datetime.date.today()
    transit = astro.natal_chart(when.year, when.month, when.day,
                                hour=12.0, ut_offset=0.0)
    t_planets = ["sun", "moon", "mercury", "venus", "mars"]
    n_targets = ["sun", "moon", "venus", "mars", "mercury"]
    found = []
    for tp in t_planets:
        for npl in n_targets:
            asp = find_aspect(transit[tp]["lon"], natal_chart[npl]["lon"])
            if asp:
                name, tone, orb = asp
                found.append((tp, npl, name, tone, orb))
    found.sort(key=lambda x: x[4])
    date_str = when.strftime("%d.%m.%Y")
    if not found:
        base = (f"📅 {date_str}\nСпокойный фон без острых транзитов — "
                f"хороший день для рутины и восстановления.")
        return base
    top = found[0]
    tp, npl, name, tone, orb = top
    tone_txt = content.DAILY_TONE.get(tone, "")
    head = (f"📅 {date_str}\n"
            f"{content.PLANET_EMOJI.get(tp,'•')} {content.PLANET_RU[tp]} сегодня "
            f"{name.lower()} твою натальную {content.PLANET_RU[npl]} "
            f"(орб {orb}°): {tone_txt}.")
    if not full:
        return head + "\n\n🔓 Полный прогноз: все транзиты дня, сфера фокуса и совет."
    lines = [head, "", "——— Все влияния дня ———"]
    for tp, npl, name, tone, orb in found[:5]:
        em = content.ASPECT_EMOJI.get(tone, "•")
        stg = content.aspect_strength(orb)
        lines.append(f"{em} {content.PLANET_RU[tp]} → {name.lower()} → "
                     f"нат. {content.PLANET_RU[npl]} ({stg}, орб {orb}°): "
                     f"{content.DAILY_TONE.get(tone,'')}")
    h = house_of(natal_chart, top[1])
    if h:
        lines.append("")
        lines.append(f"🎯 Сфера фокуса: {content.house_text(h)}.")
    lines.append("")
    lines.append(content.DISCLAIMER)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Соляр (Solar Return) — карта на момент возвращения Солнца к натальному
# ---------------------------------------------------------------------------
def _sun_lon_at(d):
    """Эклиптическая долгота Солнца в момент d (UT)."""
    ch = astro.natal_chart(d.year, d.month, d.day,
                           hour=d.hour + d.minute / 60.0, ut_offset=0.0)
    return ch["sun"]["lon"]


def solar_return_datetime(birth, year):
    """Момент (UT) солярного возвращения в указанном году."""
    natal = build_chart(birth)
    target = natal["sun"]["lon"]
    mo = int(_num(birth.get("month"), 1))
    da = int(_num(birth.get("day"), 1))
    try:
        guess = datetime.datetime(year, mo, da, 12, 0)
    except Exception:
        guess = datetime.datetime(year, 1, 1, 12, 0)
    for _ in range(10):
        cur = _sun_lon_at(guess)
        diff = ((cur - target + 180) % 360) - 180
        if abs(diff) < 0.0005:
            break
        guess = guess - datetime.timedelta(days=diff / 0.98563)
    return guess


def solar_return_chart(birth, year=None):
    """Возвращает (дата_UT, карта_соляра) на ближайший/текущий день рождения."""
    if year is None:
        today = datetime.date.today()
        year = today.year
        # если день рождения в этом году уже прошёл > месяца назад — берём следующий
        dt0 = solar_return_datetime(birth, year)
        if (datetime.datetime.now() - dt0).days > 31:
            year += 1
    dt = solar_return_datetime(birth, year)
    ut = dt.hour + dt.minute / 60.0
    chart = astro.natal_chart(dt.year, dt.month, dt.day, hour=ut, ut_offset=0.0,
                              lat=_num(birth.get("lat")),
                              lon_east=_num(birth.get("lon")))
    return dt, chart


def solar_facts(chart, dt, year):
    """Факты солярной карты для НС/фолбэка."""
    head = ("Соляр (Solar Return) на год " + str(year) + ". "
            "Момент возвращения Солнца: " +
            dt.strftime("%d.%m.%Y %H:%M UT") + ".")
    return head + "\n\n" + chart_facts(chart)


def solar_teaser(chart, dt, year):
    s = chart["sun"]
    asc = (chart.get("asc") or {}).get("sign", "")
    lines = ["☀️ Соляр " + str(year) + " — твой астро-год",
             "Солнце возвращается: " + dt.strftime("%d.%m.%Y"), ""]
    if asc:
        lines.append("↑ Асцендент соляра: " + asc +
                     " — тон и фокус всего года.")
    m = chart.get("moon", {})
    if m:
        lines.append("🌙 Луна соляра: " + m.get("sign", "") +
                     " — где будет эмоциональный центр года.")
    lines.append("")
    lines.append("⏳ Год стартует " + dt.strftime("%d.%m") +
                 " — успей открыть полный соляр до его начала, "
                 "чтобы встретить год во всеоружии.")
    lines.append("🔓 В полном соляре: все планеты года по домам, "
                 "главные темы, возможности и риски по месяцам.")
    return "\n".join(lines)


def compat_spheres_text(syn):
    """Разбор совместимости по всем сферам с прогресс-барами (для бесплатного результата)."""
    lines = ["📊 Разбор по сферам:"]
    for t in content.SYN_THEMES:
        v = syn["themes"].get(t, 0)
        ru = content.SYN_THEME_RU.get(t, t)
        lines.append(ru + ": " + str(v) + "%  " + _bar(v))
    return "\n".join(lines)


def synastry_aspects_facts(syn, name_a, name_b):
    """Только реальные межпланетные аспекты пары (без вычисленных нами %),
    чтобы ИИ сам честно оценил совместимость по фактам карт."""
    lines = [f"Пара: {name_a} и {name_b}", "",
             "Реальные межпланетные аспекты между картами:"]
    for h in syn.get("hits", []):
        pa, pb, name, tone, orb, weight, theme = h
        lines.append(f"  {content.PLANET_RU[pa]} ({name_a}) \u2014 {name} \u2014 "
                     f"{content.PLANET_RU[pb]} ({name_b}) (орб {orb}\u00b0, {tone})")
    if not syn.get("hits"):
        lines.append("  (значимых аспектов между картами не найдено)")
    return "\n".join(lines)
