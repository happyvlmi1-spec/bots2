# -*- coding: utf-8 -*-
"""Дополнительные астро-функции: фаза Луны, ретрограды, транзиты,
нумерология, быстрая совместимость по знакам. Чистый Python.
"""
import math
import datetime

import astro
import engine
import content

_TRANSIT_PLANETS = ["sun", "moon", "mercury", "venus", "mars",
                    "jupiter", "saturn"]
_RETRO_PLANETS = ["mercury", "venus", "mars", "jupiter",
                  "saturn", "uranus", "neptune", "pluto"]


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _sky(dt):
    """Положение планет на момент dt (UTC), без домов."""
    return astro.natal_chart(dt.year, dt.month, dt.day,
                             hour=dt.hour + dt.minute / 60.0, ut_offset=0.0)


# ---------- фаза Луны ----------
_PHASES = [
    ("Новолуние", "🌑", "Время начинаний и намерений. Загадывай цели, начинай новое."),
    ("Растущий серп", "🌒", "Делай первые шаги к целям, набирай обороты."),
    ("Первая четверть", "🌓", "Момент решений и преодоления препятствий. Действуй."),
    ("Растущая Луна", "🌔", "Развивай начатое, доводи дела до ума."),
    ("Полнолуние", "🌕", "Пик энергии и эмоций. Итоги, кульминации, яркие события."),
    ("Убывающая Луна", "🌖", "Отдавай, делись, завершай дела и благодари."),
    ("Последняя четверть", "🌗", "Время отпускать лишнее и переосмыслять."),
    ("Убывающий серп", "🌘", "Отдых, восстановление, подготовка к новому циклу."),
]


def moon_phase(dt=None):
    dt = dt or _utc_now()
    ch = _sky(dt)
    sun = ch["sun"]["lon"]
    moon = ch["moon"]["lon"]
    angle = (moon - sun) % 360.0
    illum = round((1 - math.cos(math.radians(angle))) / 2 * 100)
    idx = int((angle + 22.5) // 45) % 8
    name, emoji, advice = _PHASES[idx]
    return {
        "angle": round(angle, 1),
        "illum": illum,
        "name": name,
        "emoji": emoji,
        "advice": advice,
        "sign": ch["moon"]["sign"],
        "deg": ch["moon"]["deg"],
        "growing": angle < 180,
    }


def moon_phase_text(dt=None):
    p = moon_phase(dt)
    trend = "растёт" if p["growing"] else "убывает"
    return (
        p["emoji"] + " Луна сегодня: " + p["name"] +
        " (освещённость " + str(p["illum"]) + "%, " + trend + ")\n"
        "🌙 Знак: " + p["sign"] + " " + str(p["deg"]) + "°"
    )


# ---------- ретроградные планеты ----------
_RETRO_MEANING = {
    "mercury": "связь, договоры, техника, поездки — перепроверяй важное",
    "venus": "любовь и финансы — время переосмыслить, а не начинать новое",
    "mars": "энергия и напор — действуй обдуманно, не руби с плеча",
    "jupiter": "рост и возможности — пересмотр планов и убеждений",
    "saturn": "дисциплина и структура — доработка старых обязательств",
    "uranus": "перемены — внутренняя пересборка вместо внешних революций",
    "neptune": "интуиция и мечты — время ясности и развенчания иллюзий",
    "pluto": "глубинная трансформация — отпускание и возрождение",
}


def retrogrades(dt=None):
    """Список ретроградных планет сейчас (по движению долготы)."""
    dt = dt or _utc_now()
    a = _sky(dt - datetime.timedelta(days=1))
    b = _sky(dt + datetime.timedelta(days=1))
    res = []
    for p in _RETRO_PLANETS:
        delta = ((b[p]["lon"] - a[p]["lon"] + 180) % 360) - 180
        if delta < 0:
            res.append(p)
    return res


def retro_text(dt=None):
    rs = retrogrades(dt)
    if not rs:
        return "✅ Сейчас ни одна из планет не ретроградна."
    lines = ["↩️ Ретроградные планеты сейчас:\n"]
    for p in rs:
        em = content.PLANET_EMOJI.get(p, "•")
        nm = content.PLANET_RU.get(p, p)
        lines.append(em + " " + nm)
    return "\n".join(lines)


# ---------- нумерология ----------
_LIFE_PATH = {
    1: ("Лидер", "Самостоятельность, воля, инициатива. Ты рождён идти первым "
        "и вести за собой. Слабое место — эгоизм и нетерпеливость."),
    2: ("Дипломат", "Чувствительность, такт, умение сотрудничать. Твоя сила — "
        "в партнёрстве и гармонии. Избегай зависимости от чужого мнения."),
    3: ("Творец", "Самовыражение, обаяние, лёгкость. Ты блестишь в творчестве "
        "и общении. Опасность — распыление и поверхностность."),
    4: ("Строитель", "Стабильность, трудолюбие, надёжность. Ты строишь прочный "
        "фундамент. Следи за гибкостью — излишняя жёсткость мешает."),
    5: ("Искатель", "Свобода, энергия, любовь к переменам. Ты живёшь ярко "
        "и разнообразно. Риск — импульсивность и непостоянство."),
    6: ("Хранитель", "Забота, ответственность, любовь к близким. Твоё — семья, "
        "дом, гармония. Не растворяйся в других полностью."),
    7: ("Мыслитель", "Глубина, анализ, интуиция. Ты ищешь истину и смысл. "
        "Слабость — замкнутость и излишняя подозрительность."),
    8: ("Управленец", "Амбиции, власть, финансовый масштаб. Ты умеешь "
        "добиваться и управлять. Следи, чтобы деньги не затмили людей."),
    9: ("Гуманист", "Широта души, сострадание, идеалы. Ты живёшь ради "
        "большого смысла. Учись отпускать прошлое."),
    11: ("Мастер-число 11 — Проводник", "Сильная интуиция и вдохновение. "
         "Ты ведёшь других светом идей, но важно заземляться."),
    22: ("Мастер-число 22 — Строитель мира", "Масштабные замыслы и "
         "способность воплощать их в реальности. Огромный потенциал."),
    33: ("Мастер-число 33 — Учитель", "Безусловная любовь и служение людям. "
         "Редкая и ответственная энергия."),
}


def _reduce(n):
    while n > 9 and n not in (11, 22, 33):
        n = sum(int(c) for c in str(n))
    return n


def life_path(year, month, day):
    total = sum(int(c) for c in ("%04d%02d%02d" % (year, month, day)))
    return _reduce(total)


def life_path_text(year, month, day):
    n = life_path(year, month, day)
    title, desc = _LIFE_PATH.get(n, ("", ""))
    return ("🔢 Число жизненного пути: " + str(n) + "\n" +
            "«" + title + "»\n\n" + desc), n


# ---------- быстрая совместимость по знакам ----------
_ELEM = {
    "Овен": "fire", "Лев": "fire", "Стрелец": "fire",
    "Телец": "earth", "Дева": "earth", "Козерог": "earth",
    "Близнецы": "air", "Весы": "air", "Водолей": "air",
    "Рак": "water", "Скорпион": "water", "Рыбы": "water",
}
_ELEM_RU = {"fire": "Огонь 🔥", "earth": "Земля 🌍",
            "air": "Воздух 💨", "water": "Вода 💧"}
_FRIEND = {"fire": "air", "air": "fire", "earth": "water", "water": "earth"}


def zodiac_compat(sign_a, sign_b):
    ea, eb = _ELEM.get(sign_a), _ELEM.get(sign_b)
    if not ea or not eb:
        return None
    if ea == eb:
        pct, tone = 88, ("Одна стихия — вы понимаете друг друга с полуслова. "
                     "Общий темп и ценности, но берегитесь перегрева эмоций.")
    elif _FRIEND.get(ea) == eb:
        pct, tone = 80, ("Стихии-союзники — вы усиливаете друг друга и легко "
                     "вдохновляете. Очень перспективная пара.")
    else:
        pct, tone = 58, ("Разные стихии — притяжение через контраст. Интересно, "
                     "но нужно учиться слышать друг друга и уважать разницу.")
    bar = engine._bar(pct)
    return (
        "💞 Быстрая совместимость по стихиям\n\n" +
        sign_a + " (" + _ELEM_RU[ea] + ")  ↔  " + sign_b + " (" + _ELEM_RU[eb] + ")\n" +
        bar + "  " + str(pct) + "%\n\n" + tone + "\n\n"
        "💡 Это экспресс-оценка по стихиям. Для точного разбора по всем "
        "планетам сделай синастрию с реальными данными рождения."
    )


SIGN_LIST = list(_ELEM.keys())


# ---------- транзиты ----------
def transit_aspects(natal_chart, dt=None):
    """Аспекты планет сегодня к натальным. Список кортежей."""
    dt = dt or _utc_now()
    sky = _sky(dt)
    natal_bodies = ["sun", "moon", "mercury", "venus", "mars",
                    "jupiter", "saturn"]
    res = []
    for tp in _TRANSIT_PLANETS:
        for nb in natal_bodies:
            asp = engine.find_aspect(sky[tp]["lon"], natal_chart[nb]["lon"])
            if asp:
                res.append((tp, nb, asp[0], asp[1], asp[2]))
    res.sort(key=lambda x: x[4])
    return res


def transit_facts(natal_chart, dt=None):
    """Текстовые факты транзитов для ИИ/шаблона."""
    dt = dt or _utc_now()
    sky = _sky(dt)
    lines = ["Небо сегодня (транзитные положения):"]
    for tp in _TRANSIT_PLANETS:
        em = content.PLANET_EMOJI.get(tp, "•")
        nm = content.PLANET_RU.get(tp, tp)
        lines.append("- " + em + " " + nm + ": " + sky[tp]["sign"] +
                     " " + str(sky[tp]["deg"]) + "°")
    asps = transit_aspects(natal_chart, dt)
    if asps:
        lines.append("")
        lines.append("Ключевые транзитные аспекты (транзит → натал):")
        for tp, nb, name, tone, orb in asps[:8]:
            lines.append("- " + content.PLANET_RU.get(tp, tp) + " " + name +
                         " натального " + content.PLANET_RU.get(nb, nb) +
                         " (" + tone + ", орб " + str(orb) + "°)")
    return "\n".join(lines)


def transit_text_fallback(natal_chart, dt=None):
    """Шаблонный разбор транзитов, если ИИ выключен."""
    asps = transit_aspects(natal_chart, dt)
    if not asps:
        return ("Сегодня небо спокойно по отношению к твоей карте — "
                "ровный фон без резких событий.")
    lines = ["🪐 Что небо затрагивает у тебя сегодня:\n"]
    emoji = {"гармония": "💚", "слияние": "🔗",
             "напряжение": "⚡", "полярность": "⚖️"}
    for tp, nb, name, tone, orb in asps[:6]:
        em = emoji.get(tone, "•")
        lines.append(em + " " + content.PLANET_RU.get(tp, tp) +
                     " " + name + " твоего " + content.PLANET_RU.get(nb, nb) +
                     " — " + tone + ".")
    lines.append("\n💡 Гармоничные аспекты — окно возможностей, напряжённые — "
                 "зоны роста. Используй их осознанно.")
    return "\n".join(lines)


def transit_teaser(natal_chart, dt=None):
    """Короткий бесплатный «транзит дня» — одна строка-хук."""
    asps = transit_aspects(natal_chart, dt)
    if not asps:
        return "🪐 Сегодня небо спокойно к твоей карте — ровный, устойчивый фон."
    emoji = {"гармония": "💚", "слияние": "🔗",
             "напряжение": "⚡", "полярность": "⚖️"}
    tp, nb, name, tone, orb = asps[0]
    em = emoji.get(tone, "🪐")
    return (em + " Транзит дня: " + content.PLANET_RU.get(tp, tp) + " " + name +
            " твоего " + content.PLANET_RU.get(nb, nb) + " — " + tone +
            ". Подробнее — в «🪐 Транзиты».")


# ---------- знак дня (мини-игра) ----------
_DAY_VIBES = [
    "день для смелых решений — действуй первым",
    "хороший момент замедлиться и позаботиться о себе",
    "день общения — нужный разговор откроет дверь",
    "доверься интуиции — она сегодня точна",
    "время блистать — тебя заметят и оценят",
    "день порядка — разбери дела и почувствуешь облегчение",
    "ищи баланс — компромисс сегодня выгоден",
    "глубокий день — не бойся посмотреть в корень вопроса",
    "день приключений — скажи ´да´ новому",
    "день результата — доведи важное до конца",
    "день свежих идей — запиши то, что придёт в голову",
    "день доброты — помоги кому-то и получишь вдвойне",
]
_DAY_COLORS = ["красный", "зелёный", "жёлтый", "серебристый",
               "золотой", "коричневый", "голубой", "бордовый",
               "фиолетовый", "чёрный", "бирюзовый", "белый"]


def sign_of_day(dt=None):
    if dt is None:
        dt = datetime.date.today()
    o = dt.toordinal()
    sign = astro.SIGNS[o % 12]
    vibe = _DAY_VIBES[o % len(_DAY_VIBES)]
    color = _DAY_COLORS[o % len(_DAY_COLORS)]
    luck = (o % 9) + 1
    return {"sign": sign, "vibe": vibe, "color": color, "luck": luck}


def sign_of_day_text(dt=None):
    info = sign_of_day(dt)
    sign = info["sign"]
    el = content.SIGN_ELEMENT.get(sign, "air")
    el_ru = content.ELEMENT_RU.get(el, el)
    return ("🔮 Знак дня: " + sign + "\n\n"
            "Сегодня в фаворе стихия " + el_ru + ". " + info["vibe"].capitalize() + ".\n\n"
            "🍀 Число дня: " + str(info["luck"]) + "\n"
            "🎨 Цвет дня: " + info["color"] + "\n\n"
            "Совет: лови энергию этого знака — действуй в его духе.")


# ---------- резерв для разбора сферы (без ИИ) ----------
def sphere_fallback(chart, sphere):
    groups = {
        "love": ["venus", "moon", "mars"],
        "money": ["venus", "jupiter", "saturn"],
        "work": ["sun", "saturn", "mars"],
        "health": ["sun", "moon", "mars"],
    }
    titles = {
        "love": "❤️ Любовь и отношения",
        "money": "💰 Деньги и финансы",
        "work": "💼 Карьера и работа",
        "health": "🧘 Здоровье и энергия",
    }
    planets = groups.get(sphere, ["sun", "moon"])
    with_house = "asc" in chart
    lines = [titles.get(sphere, "Сфера жизни") + "\n"]
    for p in planets:
        if p in chart:
            lines.append(engine._planet_line(chart, p, with_house=with_house))
    lines.append("")
    lines.append("💡 Совет: опирайся на сильные стороны этих планет и "
                 "следи за их напряжёнными аспектами.")
    return "\n".join(lines)


def day_headline_fallback(chart, dt=None):
    """Короткая главная мысль дня без ИИ (для карточки)."""
    info = sign_of_day(dt)
    v = (info.get("vibe") or "").strip()
    if not v:
        return "Сегодня — твой день, действуй спокойно и уверенно."
    return v[:1].upper() + v[1:] + "."


def day_message_fallback(chart, dt=None):
    """Персональное послание дня без ИИ (на основе транзитов)."""
    info = sign_of_day(dt)
    teaser = transit_teaser(chart, dt)
    v = (info.get("vibe") or "").strip()
    v = (v[:1].upper() + v[1:]) if v else "День поддерживает тебя"
    return (teaser + "\n\n\U0001f48c Послание дня: " + v +
            ". Доверься этому настроению и сделай сегодня один маленький, "
            "но важный для себя шаг.\n\U0001f340 Число дня: " + str(info.get("luck", "")) +
            "  ·  \U0001f3a8 Цвет: " + str(info.get("color", "")))


def transit_alert(natal_chart, dt=None):
    """Короткий вирусный 'триггер' о важном транзите дня (или '' если спокойно).

    Ставится ВПЕРЕДИ основного текста послания дня (для вовлечения подписчиков).
    """
    try:
        asps = transit_aspects(natal_chart, dt)
    except Exception:
        asps = []
    if not asps:
        return ""
    order = {"напряжение": 0, "полярность": 1, "слияние": 2, "гармония": 3}
    asps = sorted(asps, key=lambda a: order.get(a[3], 9))
    tp, nb, name, tone, orb = asps[0]
    em = {"напряжение": "\u26a1", "полярность": "\u2696\ufe0f",
          "слияние": "\U0001f517", "гармония": "\U0001f49a"}.get(tone, "\U0001f320")
    pru = content.PLANET_RU.get(tp, tp)
    nru = content.PLANET_RU.get(nb, nb)
    if tone in ("напряжение", "полярность"):
        return (em + " Сегодня важный транзит: " + pru + " " + name + " твоего " +
                nru + " — день требует внимания, держи фокус.")
    return (em + " Сегодня небо на твоей стороне: " + pru + " " + name +
            " твоего " + nru + " — поймай это окно.")
