# -*- coding: utf-8 -*-
"""Визуал: колесо натальной карты, PDF-разбор и карточки для шеринга.

Редизайн: настоящие астро-глифы из бандл-шрифта assets/DejaVuSans.ttf,
градиентный космический фон, звёзды, кольца знаков/домов, сетка аспектов.
Водяной знак (ссылка на бота) — сверху и снизу каждой картинки.
Ссылка настраивается в .env: BOT_LINK (или BOT_USERNAME), подпись на обложке
PDF — BOT_LABEL. Пустой BOT_LINK= убирает водяной знак совсем.
"""
import io
import os
import math
import random as _random

import astro
import content

try:
    from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops
    _PIL = True
except Exception:
    _PIL = False

def _bot_link_from_env():
    """Ссылка на бота для водяного знака — берётся из .env.

    Приоритет:
      1) BOT_LINK      — что писать целиком (напр. t.me/my_astro_bot)
      2) BOT_USERNAME  — юзернейм бота, к нему подставляется t.me/
      3) фолбэк t.me/astropickbot
    Пустой BOT_LINK (BOT_LINK=) полностью отключает водяной знак.
    """
    raw = os.getenv("BOT_LINK", None)
    if raw is not None:
        link = raw.strip()
        if not link:
            return ""
    else:
        username = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
        link = ("t.me/" + username) if username else "t.me/astropickbot"
    # нормализуем: убираем протокол, чтобы подпись была короткой
    for pref in ("https://", "http://"):
        if link.lower().startswith(pref):
            link = link[len(pref):]
    return link.strip().rstrip("/")


WATERMARK = _bot_link_from_env()
# Короткое имя бота (без t.me/) — используется на обложке PDF
BOT_LABEL = os.getenv(
    "BOT_LABEL", "").strip() or (WATERMARK.split("/")[-1] if WATERMARK else "")


def available():
    return _PIL


_HERE = os.path.dirname(os.path.abspath(__file__))
_BUNDLED = os.path.join(_HERE, "assets", "DejaVuSans.ttf")
_BUNDLED_BOLD = os.path.join(_HERE, "assets", "DejaVuSans-Bold.ttf")

_SYS_REGULAR = [
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "C:\\Windows\\Fonts\\seguisym.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]
_SYS_BOLD = [
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
]


def _first_existing(paths):
    for p in paths:
        try:
            if p and os.path.exists(p):
                return p
        except Exception:
            pass
    return ""


_REG_PATH = _BUNDLED if os.path.exists(_BUNDLED) else _first_existing(_SYS_REGULAR)
_BOLD_PATH = _BUNDLED_BOLD if os.path.exists(_BUNDLED_BOLD) else _first_existing(_SYS_BOLD)
if not _BOLD_PATH:
    _BOLD_PATH = _REG_PATH

_font_cache = {}


def _font(size, bold=False):
    key = (int(size), bool(bold))
    if key in _font_cache:
        return _font_cache[key]
    path = _BOLD_PATH if bold else _REG_PATH
    f = None
    if path:
        try:
            f = ImageFont.truetype(path, int(size))
        except Exception:
            f = None
    if f is None:
        try:
            f = ImageFont.load_default()
        except Exception:
            f = None
    _font_cache[key] = f
    return f


def _tw(draw, s, font):
    try:
        return draw.textlength(s, font=font)
    except Exception:
        try:
            bb = draw.textbbox((0, 0), s, font=font)
            return bb[2] - bb[0]
        except Exception:
            return len(s) * 10


def _measure(draw, s, font):
    try:
        bb = draw.textbbox((0, 0), s, font=font)
        return bb[2] - bb[0], bb[3] - bb[1], bb[1]
    except Exception:
        return _tw(draw, s, font), 12, 0


def _ctext(draw, x, y, s, font, fill):
    if not s:
        return
    try:
        draw.text((x, y), s, font=font, fill=fill, anchor="mm")
        return
    except Exception:
        pass
    w, h, off = _measure(draw, s, font)
    draw.text((x - w / 2.0, y - h / 2.0 - off), s, font=font, fill=fill)


def _ltext(draw, x, y, s, font, fill):
    draw.text((x, y), s, font=font, fill=fill)


def _deg_pill(draw, x, y, s, font, S):
    """Градус с тёмной подложкой — читается даже рядом с глифом планеты."""
    try:
        w = _tw(draw, s, font)
        try:
            bb = font.getbbox(s)
            h = bb[3] - bb[1]
        except Exception:
            h = int(S * 0.018)
        padx = max(4, int(S * 0.006))
        pady = max(2, int(S * 0.004))
        box = [x - w / 2.0 - padx, y - h / 2.0 - pady,
               x + w / 2.0 + padx, y + h / 2.0 + pady]
        try:
            draw.rounded_rectangle(box, radius=max(4, int(S * 0.009)),
                                   fill=(10, 8, 24, 240))
        except Exception:
            draw.rectangle(box, fill=(10, 8, 24, 240))
    except Exception:
        pass
    _ctext(draw, x, y, s, font, (238, 228, 252))


def _username_tag(d, label):
    """Подпись-владелец на карточке (имя или ник). Над водяным знаком."""
    s = _clean(str(label or ""))
    if not s:
        return
    try:
        _ctext(d, _CW / 2.0, _CH - 96, s, _font(30, bold=True), (190, 182, 222))
    except Exception:
        pass


def _clean(s):
    out = []
    for ch in s or "":
        o = ord(ch)
        if o >= 0x1F000:
            continue
        if 0xFE00 <= o <= 0xFE0F:
            continue
        if 0x2190 <= o <= 0x21FF:
            continue
        if 0x2700 <= o <= 0x27BF:
            continue
        out.append(ch)
    return "".join(out).strip()


def _wrap(draw, text, font, max_w):
    words = (text or "").split(" ")
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if not cur or _tw(draw, trial, font) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _vgradient(w, h, top, bot):
    base = Image.new("RGB", (1, h), top)
    px = base.load()
    for y in range(h):
        t = y / float(max(1, h - 1))
        px[0, y] = (
            int(top[0] + (bot[0] - top[0]) * t),
            int(top[1] + (bot[1] - top[1]) * t),
            int(top[2] + (bot[2] - top[2]) * t),
        )
    return base.resize((w, h))


def _radial_glow(img, cx, cy, radius, color, strength=0.45):
    try:
        layer = Image.new("RGB", img.size, (0, 0, 0))
        dd = ImageDraw.Draw(layer)
        dd.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=color)
        layer = layer.filter(ImageFilter.GaussianBlur(radius * 0.55))
        return Image.blend(img, ImageChops.screen(img, layer), strength)
    except Exception:
        return img


def _stars(d, w, h, n=140, seed=7):
    rnd = _random.Random(seed)
    for _ in range(n):
        x = rnd.randint(0, w)
        y = rnd.randint(0, h)
        r = rnd.choice([1, 1, 1, 1, 2, 2, 3])
        b = rnd.randint(120, 255)
        tint = rnd.choice([
            (b, b, b),
            (b, b - 20, min(255, b + 10)),
            (min(255, b + 10), b - 18, b),
        ])
        if r >= 3:
            _star_poly(d, x, y, r + 3, (min(255, b + 10),) * 3, rot=rnd.randint(0, 72))
        else:
            d.ellipse([x - r, y - r, x + r, y + r], fill=tint)


def _star_poly(d, cx, cy, r, color, rot=-90, points=5, inner=0.42):
    pts = []
    for k in range(points * 2):
        ang = math.radians(rot + k * (360.0 / (points * 2)))
        rad = r if k % 2 == 0 else r * inner
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    d.polygon(pts, fill=color)


def _watermark(img, light_bg=False):
    if not WATERMARK:
        return img
    try:
        W, H = img.size
        size = max(14, int(W * 0.019))
        f = _font(size, bold=False)
        d = ImageDraw.Draw(img, "RGBA")
        col = (70, 62, 92, 175) if light_bg else (228, 224, 246, 150)
        pad = max(13, int(H * 0.016))
        text = " ".join(list(WATERMARK))
        _ctext(d, W / 2.0, pad + size / 2.0, text, f, col)
        _ctext(d, W / 2.0, H - pad - size / 2.0, text, f, col)
    except Exception:
        pass
    return img


def _finish(img, light_bg=False):
    img = _watermark(img, light_bg=light_bg)
    bio = io.BytesIO()
    img.convert("RGB").save(bio, format="PNG")
    return bio.getvalue()


# ---------------------------------------------------------------------------
# Глифы и палитра
# ---------------------------------------------------------------------------
_ZODIAC = ["\u2648", "\u2649", "\u264a", "\u264b", "\u264c", "\u264d",
           "\u264e", "\u264f", "\u2650", "\u2651", "\u2652", "\u2653"]
_PLANET = {
    "sun": "\u2609", "moon": "\u263d", "mercury": "\u263f", "venus": "\u2640",
    "mars": "\u2642", "jupiter": "\u2643", "saturn": "\u2644",
    "uranus": "\u2645", "neptune": "\u2646", "pluto": "\u2647",
    "rahu": "\u260a", "ketu": "\u260b",
    "chiron": "\u26b7", "lilith": "\u26b8", "vertex": "Vx", "fortune": "\u2297",
}
_PLANET_RU = {
    "sun": "Солнце", "moon": "Луна", "mercury": "Меркурий", "venus": "Венера",
    "mars": "Марс", "jupiter": "Юпитер", "saturn": "Сатурн", "uranus": "Уран",
    "neptune": "Нептун", "pluto": "Плутон",
    "rahu": "Восх. узел (Раху)", "ketu": "Нисх. узел (Кету)",
    "asc": "Асцендент",
    "chiron": "Хирон", "lilith": "Лилит (Чёрн. Луна)",
    "vertex": "Вертекс", "fortune": "Парс Фортуны",
}
_WHEEL_BODIES = ["sun", "moon", "mercury", "venus", "mars", "jupiter",
                 "saturn", "uranus", "neptune", "pluto", "rahu", "ketu"]

_ELEM = {
    "fire":  (255, 138, 101),
    "earth": (214, 184, 116),
    "air":   (130, 205, 240),
    "water": (150, 165, 246),
}
_ELEM_FILL = {
    "fire":  (74, 38, 38),
    "earth": (66, 58, 36),
    "air":   (34, 56, 70),
    "water": (40, 44, 78),
}

_ASPECTS = [
    (0,   8, (205, 205, 225), 2),
    (60,  5, (120, 205, 255), 2),
    (90,  6, (255, 120, 120), 2),
    (120, 7, (130, 230, 160), 2),
    (180, 8, (255, 170, 90),  2),
]


def _aspect_between(a, b):
    diff = abs((a - b) % 360.0)
    if diff > 180:
        diff = 360 - diff
    for ang, orb, col, wdt in _ASPECTS:
        if abs(diff - ang) <= orb:
            return col, wdt, ang
    return None


def _elem_of(sign):
    return content.SIGN_ELEMENT.get(sign, "air")


def _pos(cx, cy, radius, ang_deg):
    a = math.radians(ang_deg)
    return cx + radius * math.cos(a), cy - radius * math.sin(a)


def _asc_lon(chart):
    if chart.get("asc"):
        return chart["asc"]["lon"]
    return 0.0


def _scr(lon, asc_lon):
    return 180.0 + (lon - asc_lon)


def chart_wheel_png(chart, title="Натальная карта", subtitle=""):
    if not _PIL:
        return None
    try:
        img = _wheel_image(chart, title, subtitle, S=1240)
        return _finish(img, light_bg=False)
    except Exception:
        return None


def wheel_image_only(chart, S=1100):
    if not _PIL:
        return None
    try:
        return _wheel_image(chart, "", "", S=S, header=False)
    except Exception:
        return None


def _wheel_image(chart, title, subtitle, S=1240, header=True):
    band = int(S * 0.108) if header else 0
    W, H = S, S + band
    cx = S / 2.0
    cy = band + S / 2.0
    R_out = S * 0.452
    R_zod_in = S * 0.378
    R_house = S * 0.318
    R_pl = S * 0.288
    R_web = S * 0.232
    R_hub = S * 0.050

    asc = _asc_lon(chart)

    img = _vgradient(W, H, (28, 23, 56), (8, 7, 22))
    img = _radial_glow(img, cx, cy, S * 0.40, (46, 34, 80), strength=0.5)
    d = ImageDraw.Draw(img, "RGBA")
    _stars(d, W, H, n=170, seed=11)

    f_zod = _font(int(S * 0.040))
    f_house = _font(int(S * 0.019), bold=True)
    f_axis = _font(int(S * 0.018), bold=True)
    f_pl = _font(int(S * 0.038))
    f_deg = _font(int(S * 0.0145), bold=True)
    f_retro = _font(int(S * 0.016), bold=True)
    f_title = _font(int(S * 0.036), bold=True)
    f_sub = _font(int(S * 0.020))

    def circle(r, width=2, outline=(150, 140, 185), fill=None):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=outline,
                  width=width, fill=fill)

    for i in range(12):
        a0 = _scr(i * 30.0, asc)
        a1 = _scr((i + 1) * 30.0, asc)
        elem = _elem_of(astro.SIGNS[i])
        steps = 26
        poly = []
        for s in range(steps + 1):
            ang = a0 + (a1 - a0) * (s / float(steps))
            poly.append(_pos(cx, cy, R_out, ang))
        for s in range(steps, -1, -1):
            ang = a0 + (a1 - a0) * (s / float(steps))
            poly.append(_pos(cx, cy, R_zod_in, ang))
        d.polygon(poly, fill=_ELEM_FILL.get(elem, (40, 40, 60)) + (240,))

    circle(R_out, 3, outline=(190, 178, 224))
    circle(R_zod_in, 2, outline=(150, 140, 190))
    circle(R_house, 2, outline=(112, 104, 152))
    circle(R_web, 1, outline=(80, 74, 116))

    for deg in range(0, 360):
        ang = _scr(deg, asc)
        if deg % 30 == 0:
            r_in, w, col = R_zod_in, 2, (196, 186, 224)
        elif deg % 10 == 0:
            r_in, w, col = R_out - (R_out - R_zod_in) * 0.42, 2, (150, 142, 180)
        elif deg % 5 == 0:
            r_in, w, col = R_out - (R_out - R_zod_in) * 0.28, 1, (120, 114, 150)
        else:
            r_in, w, col = R_out - (R_out - R_zod_in) * 0.15, 1, (92, 88, 120)
        x1, y1 = _pos(cx, cy, R_out, ang)
        x2, y2 = _pos(cx, cy, r_in, ang)
        d.line([x1, y1, x2, y2], fill=col, width=w)

    r_glyph = (R_out + R_zod_in) / 2.0
    for i in range(12):
        ang = _scr(i * 30.0 + 15.0, asc)
        gx, gy = _pos(cx, cy, r_glyph, ang)
        col = _ELEM.get(_elem_of(astro.SIGNS[i]), (220, 220, 235))
        _ctext(d, gx, gy, _ZODIAC[i], f_zod, col)

    # АУДИТ-ФИКС 1.10c: дома рисуем ТОЛЬКО когда известно время
    # рождения (есть Асцендент). Иначе движок дома не строит —
    # не вводим юзера в заблуждение ложными куспидами.
    _has_houses = bool(chart.get("asc"))
    if _has_houses:
        asc_sign_idx = int(asc // 30) % 12
        for h in range(12):
            cusp = ((asc_sign_idx + h) % 12) * 30.0
            ang = _scr(cusp, asc)
            x1, y1 = _pos(cx, cy, R_zod_in, ang)
            x2, y2 = _pos(cx, cy, R_hub, ang)
            ang_house = h in (0, 3, 6, 9)
            d.line([x1, y1, x2, y2],
                   fill=(150, 140, 190) if ang_house else (74, 70, 108),
                   width=3 if ang_house else 1)
            mang = _scr(cusp + 15.0, asc)
            hx, hy = _pos(cx, cy, (R_house + R_web) / 2.0, mang)
            _ctext(d, hx, hy, str(h + 1), f_house, (158, 150, 188))

    def axis(lon, label, color):
        ang = _scr(lon, asc)
        x2, y2 = _pos(cx, cy, R_zod_in, ang)
        x1, y1 = _pos(cx, cy, R_hub, ang)
        d.line([x1, y1, x2, y2], fill=color, width=3)
        lx, ly = _pos(cx, cy, R_zod_in - S * 0.026, ang)
        _ctext(d, lx, ly, label, f_axis, color)

    if _has_houses:  # АУДИТ-ФИКС 1.10c: оси ASC/DSC — только при известном времени
        axis(asc, "ASC", (255, 214, 130))
        axis((asc + 180) % 360, "DSC", (190, 180, 150))

    bodies = [b for b in _WHEEL_BODIES if b in chart]
    coords = {}
    for b in bodies:
        ang = _scr(chart[b]["lon"], asc)
        coords[b] = _pos(cx, cy, R_web, ang)
    for i in range(len(bodies)):
        for j in range(i + 1, len(bodies)):
            asp = _aspect_between(chart[bodies[i]]["lon"], chart[bodies[j]]["lon"])
            if not asp:
                continue
            col, wdt, _ = asp
            x1, y1 = coords[bodies[i]]
            x2, y2 = coords[bodies[j]]
            d.line([x1, y1, x2, y2], fill=col + (150,), width=wdt)
    for b in bodies:
        x, y = coords[b]
        d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=(232, 228, 250))

    order = sorted(bodies, key=lambda b: chart[b]["lon"])
    placed = []
    _deg_labels = []
    for b in order:
        ang = _scr(chart[b]["lon"], asc)
        rad = R_pl
        for pa, pr in placed:
            if abs(((ang - pa + 180) % 360) - 180) < 8 and abs(pr - rad) < S * 0.066:
                rad -= S * 0.07
        placed.append((ang, rad))
        tx1, ty1 = _pos(cx, cy, R_zod_in, ang)
        tx2, ty2 = _pos(cx, cy, R_house, ang)
        d.line([tx1, ty1, tx2, ty2], fill=(170, 160, 205, 150), width=1)
        px, py = _pos(cx, cy, rad, ang)
        rr = S * 0.029
        ecol = _ELEM.get(_elem_of(chart[b]["sign"]), (210, 205, 235))
        d.ellipse([px - rr, py - rr, px + rr, py + rr],
                  fill=(18, 16, 36, 235), outline=ecol, width=2)
        _ctext(d, px, py, _PLANET.get(b, "?"), f_pl, (246, 244, 255))
        dlbl = str(int(chart[b]["deg"])) + "\u00b0"
        lx, ly = _pos(cx, cy, rad - rr - S * 0.024, ang)
        _deg_labels.append((lx, ly, dlbl))
        if chart[b].get("retro"):
            rxx, ryy = _pos(cx, cy, rad + rr + S * 0.013, ang)
            _ctext(d, rxx, ryy, "\u211e", f_retro, (255, 150, 150))

    # Градусы — отдельным слоем поверх всех планет, с подложкой,
    # чтобы глифы их не перекрывали и градусы всегда были читаемы.
    for lx, ly, dlbl in _deg_labels:
        _deg_pill(d, lx, ly, dlbl, f_deg, S)

    circle(R_hub, 2, outline=(160, 150, 200), fill=(16, 14, 32, 255))
    _star_poly(d, cx, cy, R_hub * 0.62, (255, 224, 150), rot=-90)
    _star_poly(d, cx, cy, R_hub * 0.30, (255, 245, 220), rot=-90)

    if header:
        _ctext(d, W / 2.0, band * 0.46, _clean(title), f_title, (245, 241, 255))
        if subtitle:
            _ctext(d, W / 2.0, band * 0.80, _clean(subtitle), f_sub, (190, 182, 218))

    return img


# ---------------------------------------------------------------------------
# PDF-РАЗБОР (многостраничный)
# ---------------------------------------------------------------------------
_PW, _PH = 1240, 1754
_MARGIN = 110
_PAPER_TOP = (247, 244, 252)
_PAPER_BOT = (236, 231, 246)
_INK = (38, 32, 60)
_INK_SOFT = (92, 84, 120)
_ACCENT = (123, 86, 196)
_ACCENT2 = (208, 160, 92)


def _pdf_paper():
    img = _vgradient(_PW, _PH, _PAPER_TOP, _PAPER_BOT)
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([46, 46, _PW - 46, _PH - 46], outline=(214, 206, 230), width=2)
    d.rectangle([54, 54, _PW - 54, _PH - 54], outline=(228, 222, 240), width=1)
    return img, d


def _pdf_pagefoot(d, page_no=None):
    if page_no:
        _ctext(d, _PW / 2.0, _PH - 78, str(page_no), _font(22, bold=True), _INK_SOFT)


def _section_split(sections):
    raw = "\n\n".join(s for s in (sections or []) if s)
    blocks = []
    cur_title = ""
    cur_lines = []

    def flush():
        if cur_title or cur_lines:
            blocks.append((cur_title, list(cur_lines)))

    for ln in raw.split("\n"):
        t = ln.rstrip()
        s = t.strip()
        is_head = False
        h = s
        if s.startswith("#"):
            h = s.lstrip("#").strip()
            is_head = True
        elif len(s) >= 3 and s.startswith("**") and s.endswith("**") and len(s) < 90:
            h = s.strip("*").strip()
            is_head = True
        if is_head:
            flush()
            cur_title = _clean(h)
            cur_lines = []
        else:
            cur_lines.append(t)
    flush()
    return blocks


def _strip_inline(s):
    return _clean((s or "").replace("**", "").replace("__", "").replace("`", ""))


def reading_pdf_bytes(title, sections, subtitle="", chart=None):
    if not _PIL:
        return None
    try:
        pages = [_pdf_cover(title, subtitle)]
        if chart is not None:
            pages.append(_pdf_wheel_page(chart))
            pages.append(_pdf_positions_page(chart))
        pages.extend(_pdf_content_pages(sections, start_no=len(pages)))
        if not pages:
            return None
        out = io.BytesIO()
        pages[0].convert("RGB").save(
            out, format="PDF", save_all=True,
            append_images=[p.convert("RGB") for p in pages[1:]],
            resolution=150.0)
        return out.getvalue()
    except Exception:
        return None


def _pdf_cover(title, subtitle):
    img = _vgradient(_PW, _PH, (30, 24, 60), (8, 7, 22))
    cx = _PW / 2.0
    img = _radial_glow(img, cx, _PH * 0.40, _PW * 0.46, (60, 42, 104), strength=0.55)
    d = ImageDraw.Draw(img, "RGBA")
    _stars(d, _PW, _PH, n=220, seed=21)
    d.rectangle([60, 60, _PW - 60, _PH - 60], outline=(150, 132, 196), width=2)
    d.rectangle([72, 72, _PW - 72, _PH - 72], outline=(96, 84, 140), width=1)
    ey = _PH * 0.34
    for rr, cc in [(170, (50, 40, 92)), (120, (66, 52, 120))]:
        d.ellipse([cx - rr, ey - rr, cx + rr, ey + rr], outline=cc, width=3)
    _star_poly(d, cx, ey, 96, (255, 222, 150), rot=-90)
    _star_poly(d, cx, ey, 44, (255, 246, 222), rot=-90)
    f_kicker = _font(30, bold=True)
    f_title = _font(74, bold=True)
    f_sub = _font(34)
    _ctext(d, cx, _PH * 0.55, "ПЕРСОНАЛЬНЫЙ РАЗБОР", f_kicker, (202, 178, 240))
    for i, line in enumerate(_wrap(d, _clean(title), f_title, _PW - 320)):
        _ctext(d, cx, _PH * 0.605 + i * 84, line, f_title, (246, 242, 255))
    if subtitle:
        _ctext(d, cx, _PH * 0.70, _clean(subtitle), f_sub, (196, 186, 224))
    d.line([cx - 120, _PH * 0.755, cx + 120, _PH * 0.755], fill=(150, 132, 196), width=2)
    if BOT_LABEL:
        _ctext(d, cx, _PH * 0.79, BOT_LABEL, f_sub, (210, 196, 236))
    return _watermark(img, light_bg=False)


def _pdf_wheel_page(chart):
    img = _vgradient(_PW, _PH, (26, 22, 52), (10, 9, 26))
    d = ImageDraw.Draw(img, "RGBA")
    _stars(d, _PW, _PH, n=150, seed=33)
    d.rectangle([60, 60, _PW - 60, _PH - 60], outline=(120, 108, 162), width=2)
    _ctext(d, _PW / 2.0, 150, "Карта-колесо", _font(46, bold=True), (245, 241, 255))
    wheel = _wheel_image(chart, "", "", S=980, header=False)
    if wheel is not None:
        wx = int((_PW - wheel.width) / 2)
        img.paste(wheel, (wx, 230))
    f_l = _font(26)
    ly = 230 + 980 + 40
    items = [("Соединение", (205, 205, 225)), ("Секстиль", (120, 205, 255)),
             ("Квадрат", (255, 120, 120)), ("Трин", (130, 230, 160)),
             ("Оппозиция", (255, 170, 90))]
    total_w = sum(_tw(d, t, f_l) + 90 for t, _ in items)
    x = (_PW - total_w) / 2.0
    for t, c in items:
        d.line([x, ly + 16, x + 46, ly + 16], fill=c, width=4)
        _ltext(d, x + 58, ly, t, f_l, (210, 204, 236))
        x += _tw(d, t, f_l) + 90
    return _watermark(img, light_bg=False)


def _pdf_positions_page(chart):
    img, d = _pdf_paper()
    _ltext(d, _MARGIN, 120, "Положения планет", _font(46, bold=True), _INK)
    d.line([_MARGIN, 196, _PW - _MARGIN, 196], fill=_ACCENT, width=3)
    f_hdr = _font(26, bold=True)
    f_row = _font(28)
    f_g = _font(30)
    cols = [_MARGIN + 10, _MARGIN + 90, _MARGIN + 360, _MARGIN + 640, _MARGIN + 840]
    y = 240
    _ltext(d, cols[1], y, "Планета", f_hdr, _INK_SOFT)
    _ltext(d, cols[2], y, "Знак", f_hdr, _INK_SOFT)
    _ltext(d, cols[3], y, "Градус", f_hdr, _INK_SOFT)
    _ltext(d, cols[4], y, "R", f_hdr, _INK_SOFT)
    y += 54
    d.line([_MARGIN, y, _PW - _MARGIN, y], fill=(212, 204, 228), width=1)
    y += 16
    rows = [b for b in _WHEEL_BODIES if b in chart]
    if chart.get("asc"):
        rows = ["asc"] + rows
    for i, b in enumerate(rows):
        if i % 2 == 0:
            d.rectangle([_MARGIN, y - 6, _PW - _MARGIN, y + 52], fill=(243, 239, 250))
        info = chart[b]
        col = _ELEM.get(_elem_of(info["sign"]), _ACCENT)
        _ctext(d, cols[0] + 26, y + 22, _PLANET.get(b, "\u2736"), f_g, col)
        _ltext(d, cols[1], y + 6, _PLANET_RU.get(b, b), f_row, _INK)
        _ltext(d, cols[2], y + 6, info["sign"], f_row, _INK)
        _ltext(d, cols[3], y + 6, str(round(info["deg"], 1)) + "\u00b0", f_row, _INK)
        if info.get("retro"):
            _ltext(d, cols[4], y + 6, "\u211e", f_row, (190, 70, 70))
        y += 58
    _pdf_pagefoot(d)
    return _watermark(img, light_bg=True)


def _pdf_content_pages(sections, start_no=0):
    blocks = _section_split(sections)
    if not blocks:
        return []
    pages = []
    f_h = _font(40, bold=True)
    f_body = _font(29)
    line_h = 46
    para_gap = 22
    head_gap = 40
    top = 140
    bottom = _PH - 150

    img, d = _pdf_paper()
    y = top
    page_no = [start_no + 1]

    def new_page():
        nonlocal img, d, y
        _pdf_pagefoot(d, page_no[0])
        _watermark(img, light_bg=True)
        pages.append(img)
        page_no[0] += 1
        img, d = _pdf_paper()
        y = top

    def ensure(h):
        nonlocal y
        if y + h > bottom:
            new_page()

    for title, lines in blocks:
        if title:
            ensure(line_h + head_gap)
            for t in _wrap(d, title, f_h, _PW - 2 * _MARGIN - 30):
                _ltext(d, _MARGIN + 20, y, t, f_h, _ACCENT)
                y += 52
            d.line([_MARGIN + 20, y + 2, _MARGIN + 110, y + 2], fill=_ACCENT2, width=4)
            y += head_gap
        for raw in lines:
            s = _strip_inline(raw)
            if not s.strip():
                y += para_gap
                continue
            bullet = False
            if s.lstrip().startswith("- ") or s.lstrip().startswith("\u2022"):
                bullet = True
                s = s.lstrip()[2:].strip()
            indent = 46 if bullet else 0
            wl = _wrap(d, s, f_body, _PW - 2 * _MARGIN - 20 - indent)
            for i, t in enumerate(wl):
                ensure(line_h)
                x = _MARGIN + 20 + indent
                if bullet and i == 0:
                    d.ellipse([_MARGIN + 28, y + 16, _MARGIN + 40, y + 28], fill=_ACCENT)
                _ltext(d, x, y, t, f_body, _INK)
                y += line_h
            y += para_gap
    _pdf_pagefoot(d, page_no[0])
    _watermark(img, light_bg=True)
    pages.append(img)
    return pages


# ---------------------------------------------------------------------------
# КАРТОЧКИ для шеринга (единый премиальный стиль)
# ---------------------------------------------------------------------------
_CW, _CH = 1080, 1350

_SIGN_IDX = {s: i for i, s in enumerate(astro.SIGNS)}


def _card_base(top, bot, glow, seed=5):
    img = _vgradient(_CW, _CH, top, bot)
    img = _radial_glow(img, _CW / 2.0, _CH * 0.32, _CW * 0.55, glow, strength=0.5)
    d = ImageDraw.Draw(img, "RGBA")
    _stars(d, _CW, _CH, n=170, seed=seed)
    try:
        d.rounded_rectangle([40, 40, _CW - 40, _CH - 40], radius=46,
                            outline=(255, 255, 255, 55), width=3)
        d.rounded_rectangle([50, 50, _CW - 50, _CH - 50], radius=38,
                            outline=(255, 255, 255, 22), width=1)
    except Exception:
        d.rectangle([40, 40, _CW - 40, _CH - 40], outline=(255, 255, 255, 40), width=2)
    return img, d


def _zod_glyph(sign):
    i = _SIGN_IDX.get(sign)
    return _ZODIAC[i] if i is not None else "\u2737"


def _badge(d, cx, cy, r, glyph, ring, glyph_col=(250, 248, 255)):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(20, 17, 40, 235),
              outline=ring, width=4)
    _ctext(d, cx, cy, glyph, _font(int(r * 1.05)), glyph_col)


def daily_card_png(name, date_str, headline, mood="", title="\u041f\u0420\u041e\u0413\u041d\u041e\u0417 \u0414\u041d\u042f", username=""):
    if not _PIL:
        return None
    try:
        img, d = _card_base((44, 28, 78), (10, 8, 26), (96, 56, 150), seed=8)
        cx = _CW / 2.0
        _ctext(d, cx, 120, _clean(title), _font(34, bold=True), (206, 186, 242))
        _ctext(d, cx, 172, _clean(date_str), _font(30), (180, 170, 214))
        # лунная эмблема
        _badge(d, cx, 296, 78, "\u263d", (255, 214, 140))
        # крупная цитата — герой карточки (охотно кидают в сторис).
        # Весь блок (открывающая кавычка + строки + закрывающая) центрируем
        # по вертикали в свободной зоне между эмблемой и подвалом, чтобы
        # ничего не накладывалось друг на друга.
        text = _clean(headline) or ""
        fs = 64
        for fs in (64, 58, 52, 46, 40):
            f_main = _font(fs, bold=True)
            lines = _wrap(d, text, f_main, _CW - 220)
            if len(lines) <= 5:
                break
        lines = lines[:6]
        f_main = _font(fs, bold=True)
        line_h = int(fs * 1.24)

        q_fs = min(96, int(fs * 1.45))
        f_quote = _font(q_fs, bold=True)
        q_h = int(q_fs * 0.5)          # видимая высота глифа кавычки
        gap = int(fs * 0.46)           # отступ между кавычками и текстом

        block_h = q_h + gap + len(lines) * line_h + gap + q_h
        zone_top = 410                 # сразу под лунной эмблемой
        zone_bot = _CH - 250           # над подписью «— для …»
        top = zone_top + max(0, (zone_bot - zone_top - block_h) / 2.0)

        # открывающая кавычка
        _ctext(d, cx, top + q_h / 2.0, "\u201c", f_quote, (255, 214, 140))
        # строки заголовка
        ty = top + q_h + gap + line_h / 2.0
        for ln in lines:
            _ctext(d, cx, ty, ln, f_main, (250, 248, 255))
            ty += line_h
        # закрывающая кавычка
        _ctext(d, cx, ty - line_h / 2.0 + gap + q_h / 2.0,
               "\u201d", f_quote, (255, 214, 140))
        if name:
            _ctext(d, cx, _CH - 220, "— для " + _clean(name), _font(32), (198, 188, 228))
        if mood:
            _ctext(d, cx, _CH - 166, _clean(mood), _font(30, bold=True), (255, 206, 120))
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None


def natal_card_png(name, sun="", moon="", asc="", tagline="", username=""):
    if not _PIL:
        return None
    try:
        img, d = _card_base((34, 26, 70), (8, 7, 24), (80, 56, 150), seed=14)
        cx = _CW / 2.0
        _ctext(d, cx, 150, "НАТАЛЬНАЯ КАРТА", _font(40, bold=True), (210, 192, 246))
        if name:
            _ctext(d, cx, 210, _clean(name), _font(36), (196, 186, 226))
        # три ключевые точки: Солнце / Луна / Асцендент
        trip = [("\u2609", "Солнце", sun, (255, 196, 120)),
                ("\u263d", "Луна", moon, (170, 200, 255)),
                ("ASC", "Асцендент", asc, (160, 240, 190))]
        bx = [cx - 300, cx, cx + 300]
        by = 380
        for (g, lbl, val, col), x in zip(trip, bx):
            if g == "ASC":
                d.ellipse([x - 86, by - 86, x + 86, by + 86], fill=(20, 17, 40, 235),
                          outline=col, width=4)
                _ctext(d, x, by, "ASC", _font(46, bold=True), col)
            else:
                _badge(d, x, by, 86, g, col)
            _ctext(d, x, by + 122, lbl, _font(30), (190, 182, 220))
            _ctext(d, x, by + 166, _clean(val) or "\u2014", _font(34, bold=True), (244, 240, 255))
        # фраза, описывающая личность
        _ctext(d, cx, 760, "ТВОЯ ЛИЧНОСТЬ", _font(32, bold=True), (255, 224, 150))
        d.line([cx - 130, 800, cx + 130, 800], fill=(255, 214, 140, 180), width=2)
        f_phrase = _font(50, bold=True)
        lines = _wrap(d, _clean(tagline), f_phrase, _CW - 200)[:5]
        ty = 880
        for ln in lines:
            _ctext(d, cx, ty, ln, f_phrase, (250, 248, 255))
            ty += 66
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None


def natal_positions_card_png(chart, name="", username=""):
    """Карта-портрет: ВСЕ планеты по знакам и домам. Делается локально
    (красиво и шаблонно, как карточка совместимости), без ИИ."""
    if not _PIL:
        return None
    try:
        img, d = _card_base((30, 24, 70), (8, 7, 24), (88, 60, 152), seed=17)
        cx = _CW / 2.0
        _ctext(d, cx, 116, "НАТАЛЬНАЯ КАРТА", _font(40, bold=True), (210, 192, 246))
        if name:
            _ctext(d, cx, 172, _clean(name), _font(34), (196, 186, 226))
        order = ["asc", "sun", "moon", "mercury", "venus", "mars", "jupiter",
                 "saturn", "uranus", "neptune", "pluto", "chiron",
                 "rahu", "ketu", "lilith", "fortune", "vertex"]
        rows = [b for b in order
                if isinstance(chart.get(b), dict) and chart[b].get("sign")]
        asc_sign = (chart.get("asc") or {}).get("sign")
        asc_i = _SIGN_IDX.get(asc_sign) if asc_sign else None
        top = 252
        bottom = _CH - 140
        n = max(1, len(rows))
        row_h = max(56, min(84, int((bottom - top) / n)))
        x_pl_glyph = 116
        x_pl_name = 170
        x_sign_glyph = 558
        x_sign_name = 600
        x_house = _CW - 96
        f_hdr = _font(24, bold=True)
        _ltext(d, x_pl_name, top - 52, "Планета", f_hdr, (168, 158, 198))
        _ltext(d, x_sign_name, top - 52, "Знак", f_hdr, (168, 158, 198))
        _ctext(d, x_house - 30, top - 40, "Дом", f_hdr, (168, 158, 198))
        try:
            d.line([80, top - 12, _CW - 80, top - 12], fill=(255, 255, 255, 45), width=2)
        except Exception:
            pass
        y = top
        for i, b in enumerate(rows):
            info = chart[b]
            sign = info.get("sign", "")
            col = _ELEM.get(_elem_of(sign), (210, 192, 246))
            if i % 2 == 0:
                try:
                    d.rounded_rectangle([80, y + 5, _CW - 80, y + row_h - 5],
                                        radius=16, fill=(255, 255, 255, 16))
                except Exception:
                    pass
            yc = y + row_h / 2.0
            is_asc = (b == "asc")
            _ctext(d, x_pl_glyph, yc, ("AC" if is_asc else _PLANET.get(b, "\u2736")),
                   _font(28 if is_asc else 34, bold=is_asc), col)
            nmf, nmt = _fit_label(d, _PLANET_RU.get(b, b),
                                  x_sign_glyph - x_pl_name - 40,
                                  size=30, min_size=20)
            _ltext(d, x_pl_name, yc - 24, nmt, nmf, (244, 240, 255))
            sub = ""
            deg = info.get("deg")
            try:
                if deg is not None:
                    sub = str(int(deg)) + "\u00b0"
            except Exception:
                sub = ""
            if info.get("retro"):
                sub = (sub + "  " if sub else "") + "\u211e"
            if sub:
                _ltext(d, x_pl_name, yc + 8, sub, _font(22), (172, 164, 202))
            _ctext(d, x_sign_glyph, yc, _zod_glyph(sign), _font(34), col)
            sgf, sgt = _fit_label(d, sign, x_house - x_sign_name - 90, size=30, min_size=20)
            _ltext(d, x_sign_name, yc - 18, sgt, sgf, (236, 230, 250))
            house = None
            si = _SIGN_IDX.get(sign)
            if asc_i is not None and si is not None:
                house = ((si - asc_i) % 12) + 1
            _ctext(d, x_house - 30, yc, (str(house) if house else "\u2014"),
                   _font(30, bold=True), (255, 224, 150))
            y += row_h
        if asc_i is None:
            _ctext(d, cx, _CH - 116,
                   "Дома не рассчитаны — нет точного времени рождения",
                   _font(22), (168, 160, 198))
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None


_ASPECT_COLOR = {
    "\u0441\u043b\u0438\u044f\u043d\u0438\u0435": (255, 214, 140),   # соединение — золото
    "\u0433\u0430\u0440\u043c\u043e\u043d\u0438\u044f": (150, 230, 170),  # трин/секстиль — зелёный
    "\u043d\u0430\u043f\u0440\u044f\u0436\u0435\u043d\u0438\u0435": (255, 150, 120),  # квадратура — коралл
    "\u043f\u043e\u043b\u044f\u0440\u043d\u043e\u0441\u0442\u044c": (170, 200, 255),  # оппозиция — голубой
}
_ASPECT_SYM = {
    "\u0421\u043e\u0435\u0434\u0438\u043d\u0435\u043d\u0438\u0435": "\u260c",
    "\u0421\u0435\u043a\u0441\u0442\u0438\u043b\u044c": "\u26b9",
    "\u041a\u0432\u0430\u0434\u0440\u0430\u0442\u0443\u0440\u0430": "\u25a1",
    "\u0422\u0440\u0438\u043d": "\u25b3",
    "\u041e\u043f\u043f\u043e\u0437\u0438\u0446\u0438\u044f": "\u260d",
}


def _aspect_glyph(d, cx, cy, nm, col):
    """Рисует значок аспекта фигурами (не шрифтом) — чтобы никогда
    не было «тофу» при отсутствии глифа в шрифте."""
    r = 15
    w = 4
    try:
        if nm == "\u041a\u0432\u0430\u0434\u0440\u0430\u0442\u0443\u0440\u0430":  # □
            d.rectangle([cx - r, cy - r, cx + r, cy + r], outline=col, width=w)
        elif nm == "\u0422\u0440\u0438\u043d":  # △
            pts = [(cx, cy - r - 2), (cx - r - 1, cy + r - 1), (cx + r + 1, cy + r - 1)]
            d.line([pts[0], pts[1]], fill=col, width=w)
            d.line([pts[1], pts[2]], fill=col, width=w)
            d.line([pts[2], pts[0]], fill=col, width=w)
        elif nm == "\u0421\u043e\u0435\u0434\u0438\u043d\u0435\u043d\u0438\u0435":  # ⊕ кольцо + центр
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=col, width=w)
            d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=col)
        elif nm == "\u041e\u043f\u043f\u043e\u0437\u0438\u0446\u0438\u044f":  # ∘—∘ две окружности
            rr = 7
            d.ellipse([cx - 15, cy - rr, cx - 15 + 2 * rr, cy + rr], outline=col, width=3)
            d.ellipse([cx + 15 - 2 * rr, cy - rr, cx + 15, cy + rr], outline=col, width=3)
            d.line([cx - 15 + rr, cy, cx + 15 - rr, cy], fill=col, width=3)
        else:  # Секстиль и прочее — шестилучевая звёздочка ✱
            for ang in (90, 30, -30):
                dx = r * math.cos(math.radians(ang))
                dy = r * math.sin(math.radians(ang))
                d.line([(cx - dx, cy - dy), (cx + dx, cy + dy)], fill=col, width=w)
    except Exception:
        pass


def natal_aspects_card_png(asps, name="", username=""):
    """Карточка АСПЕКТОВ — все углы между планетами, картинкой
    (локально, без ИИ). asps = engine.all_aspects(chart): (pa, pb, name, tone, orb)."""
    if not _PIL:
        return None
    try:
        img, d = _card_base((26, 22, 64), (8, 7, 24), (84, 60, 152), seed=23)
        cx = _CW / 2.0
        _ctext(d, cx, 116, "\u0410\u0421\u041f\u0415\u041a\u0422\u042b \u041a\u0410\u0420\u0422\u042b", _font(40, bold=True), (210, 192, 246))
        if name:
            _ctext(d, cx, 172, _clean(name), _font(34), (196, 186, 226))
        asps = list(asps or [])
        if not asps:
            _ctext(d, cx, _CH / 2.0 - 20,
                   "\u0421\u0438\u043b\u044c\u043d\u044b\u0445 \u0430\u0441\u043f\u0435\u043a\u0442\u043e\u0432 \u0432 \u043f\u0440\u0435\u0434\u0435\u043b\u0430\u0445 \u043e\u0440\u0431\u043e\u0432 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u043e \u2014",
                   _font(30), (220, 214, 244))
            _ctext(d, cx, _CH / 2.0 + 28, "\u0440\u0435\u0434\u043a\u0430\u044f, \u00ab\u0441\u0432\u043e\u0431\u043e\u0434\u043d\u0430\u044f\u00bb \u043a\u0430\u0440\u0442\u0430.",
                   _font(30), (220, 214, 244))
            _username_tag(d, username)
            return _finish(img, light_bg=False)
        asps = asps[:14]
        top = 252
        bottom = _CH - 140
        n = max(1, len(asps))
        row_h = max(54, min(82, int((bottom - top) / n)))
        x_strip = 92
        x_sym = 130
        x_text = 178
        x_orb = _CW - 96
        f_hdr = _font(24, bold=True)
        _ltext(d, x_text, top - 52, "\u041f\u043b\u0430\u043d\u0435\u0442\u044b \u0438 \u0430\u0441\u043f\u0435\u043a\u0442", f_hdr, (168, 158, 198))
        _ctext(d, x_orb - 40, top - 40, "\u041e\u0440\u0431", f_hdr, (168, 158, 198))
        try:
            d.line([80, top - 12, _CW - 80, top - 12], fill=(255, 255, 255, 45), width=2)
        except Exception:
            pass
        y = top
        for i, asp in enumerate(asps):
            pa, pb, nm, tone, orb = asp[0], asp[1], asp[2], asp[3], asp[4]
            col = _ASPECT_COLOR.get(tone, (210, 192, 246))
            if i % 2 == 0:
                try:
                    d.rounded_rectangle([80, y + 5, _CW - 80, y + row_h - 5],
                                        radius=16, fill=(255, 255, 255, 16))
                except Exception:
                    pass
            yc = y + row_h / 2.0
            try:
                d.rounded_rectangle([x_strip, y + 14, x_strip + 8, y + row_h - 14],
                                    radius=4, fill=col)
            except Exception:
                pass
            _aspect_glyph(d, x_sym, yc, nm, col)
            ga = _PLANET.get(pa, "\u2736")
            gb = _PLANET.get(pb, "\u2736")
            na = _PLANET_RU.get(pa, pa)
            nb = _PLANET_RU.get(pb, pb)
            label = ga + " " + na + "  " + nm.lower() + "  " + gb + " " + nb
            lf, lt = _fit_label(d, label, x_orb - x_text - 130, size=30, min_size=19, bold=False)
            _ltext(d, x_text, yc - 18, lt, lf, (244, 240, 255))
            try:
                ostr = str(orb) + "\u00b0"
            except Exception:
                ostr = ""
            _ctext(d, x_orb - 56, yc - 12, ostr, _font(28, bold=True), (255, 224, 150))
            _ctext(d, x_orb - 56, yc + 18, content.aspect_strength(orb), _font(19), (172, 164, 202))
            y += row_h
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None


def _score_color(pct):
    """Единый цвет для всех элементов — розовый. Без «светофора»:
    кольцо, проценты, сердце и все бары используют один оттенок.
    Аргумент pct сохранён для совместимости вызовов.
    """
    return (240, 110, 150)


def _mini_bar(d, x0, x1, y, h, pct, color):
    """Горизонтальный мини-бар прогресса (0..100)."""
    try:
        pp = max(0, min(100, int(pct)))
    except Exception:
        pp = 0
    fill_x = x0 + int((x1 - x0) * pp / 100.0)
    try:
        d.rounded_rectangle([x0, y, x1, y + h], radius=h // 2, fill=(255, 255, 255, 30))
        if fill_x > x0 + h:
            d.rounded_rectangle([x0, y, fill_x, y + h], radius=h // 2, fill=color)
    except Exception:
        d.rectangle([x0, y, x1, y + h], fill=(255, 255, 255, 30))
        d.rectangle([x0, y, fill_x, y + h], fill=color)


def _fit_label(draw, s, max_w, size=26, bold=True, min_size=18):
    """АУДИТ-ФИКС: подбирает размер шрифта под ширину max_w; если и на
    минимальном не влезает — обрезает с многоточием. Не даёт подписи
    заехать на соседние элементы (шкалу/сердечко/проценты)."""
    s = _clean(s) or ""
    sz = size
    while sz > min_size:
        f = _font(sz, bold=bold)
        if _tw(draw, s, f) <= max_w:
            return f, s
        sz -= 1
    f = _font(min_size, bold=bold)
    if _tw(draw, s, f) <= max_w:
        return f, s
    ell = "\u2026"
    while s and _tw(draw, s + ell, f) > max_w:
        s = s[:-1]
    return f, ((s.rstrip() + ell) if s else ell)


def compat_card_png(name_a, name_b, score, tagline="", username="", spheres=None, fact=""):
    if not _PIL:
        return None
    try:
        sc = _score_color(score)
        glow = tuple(int(c * 0.5) for c in sc)
        img, d = _card_base((58, 24, 64), (10, 8, 26), glow, seed=20)
        cx = _CW / 2.0
        _ctext(d, cx, 140, "СОВМЕСТИМОСТЬ", _font(40, bold=True), (245, 196, 224))
        # АУДИТ-ФИКС: длинные имена подгоняются по ширине и не налезают на ♥ по центру
        naf, natxt = _fit_label(d, _clean(name_a) or "Ты", 360, size=38, min_size=24)
        nbf, nbtxt = _fit_label(d, _clean(name_b) or "Он/Она", 360, size=38, min_size=24)
        _ctext(d, cx - 240, 250, natxt, naf, (244, 240, 255))
        _ctext(d, cx, 250, "♥", _font(56), sc)
        _ctext(d, cx + 240, 250, nbtxt, nbf, (244, 240, 255))
        # кольцо прогресса — цвет ЧЕСТНО отражает реальную совместимость
        r = 175
        cy = 500
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(70, 50, 80), width=22)
        try:
            frac = max(0, min(100, int(score))) / 100.0
            d.arc([cx - r, cy - r, cx + r, cy + r], -90, -90 + int(360 * frac),
                  fill=sc, width=22)
        except Exception:
            pass
        _ctext(d, cx, cy - 18, str(int(score)) + "%", _font(110, bold=True), (255, 240, 248))
        _ctext(d, cx, cy + 80, "совпадение", _font(34), (220, 196, 214))
        ty = 720
        if spheres:
            _ctext(d, cx, 700, "ПО СФЕРАМ", _font(30, bold=True), (255, 224, 150))
            yc = 772
            for label, pct in list(spheres)[:3]:
                col = _score_color(pct)
                # АУДИТ-ФИКС: подпись подгоняется под ширину до шкалы (x=96..476),
                # больше не заезжает под бар прогресса
                lf, ltxt = _fit_label(d, label, 380, size=26)
                _ltext(d, 96, yc - 13, ltxt, lf, (228, 220, 244))
                _mini_bar(d, 500, 856, yc - 10, 20, pct, col)
                _ctext(d, 952, yc, str(int(pct)) + "%", _font(26, bold=True), col)
                yc += 72
            ty = yc + 34
        if fact:
            f = _font(32, bold=True)
            for ln in _wrap(d, "★ " + _clean(fact), f, _CW - 220)[:2]:
                _ctext(d, cx, ty, ln, f, (255, 226, 170))
                ty += 44
            ty += 18
        if tagline:
            f = _font(36, bold=True)
            for ln in _wrap(d, _clean(tagline), f, _CW - 220)[:3]:
                _ctext(d, cx, ty, ln, f, (250, 240, 248))
                ty += 50
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None


def signday_card_png(sign, vibe, color="", luck=0, username=""):
    if not _PIL:
        return None
    try:
        elem = _elem_of(sign)
        accent = _ELEM.get(elem, (255, 214, 140))
        img, d = _card_base((30, 26, 66), (8, 7, 24), tuple(int(c * 0.5) for c in accent), seed=27)
        cx = _CW / 2.0
        _ctext(d, cx, 150, "ЗНАК ДНЯ", _font(40, bold=True), (210, 200, 240))
        _badge(d, cx, 400, 150, _zod_glyph(sign), accent)
        _ctext(d, cx, 600, _clean(sign), _font(58, bold=True), (250, 248, 255))
        if vibe:
            f = _font(40)
            ty = 720
            for ln in _wrap(d, _clean(vibe), f, _CW - 200)[:4]:
                _ctext(d, cx, ty, ln, f, (216, 208, 238))
                ty += 54
        if color:
            _ctext(d, cx, _CH - 280, "Цвет дня: " + _clean(color), _font(34), (200, 192, 226))
        try:
            lk = max(0, min(5, int(luck)))
            stars = "\u2605" * lk + "\u2606" * (5 - lk)
            _ctext(d, cx, _CH - 215, stars, _font(46), accent)
        except Exception:
            pass
        _username_tag(d, username)
        return _finish(img, light_bg=False)
    except Exception:
        return None



def personality_card_png(name="", sun="", moon="", asc="", archetype="", gift="", shadow="", username="", essence=""):
    """Shareable identity artifact: премиальная AI-карточка личности.

    Layout safety:
    - AI-текст принимается только как короткие поля;
    - здесь всё дополнительно режется, подгоняется по пикселям, переносится;
    - каждый текстовый блок имеет максимум строк и свою зону по Y.
    """
    if not _PIL:
        return None
    W, H = _CW, _CH
    img, d = _card_base((16, 14, 38), (78, 46, 118), (170, 112, 255), seed=61)

    def clean_limit(text, chars):
        text = _clean(text or "").replace("\n", " ")
        while "  " in text:
            text = text.replace("  ", " ")
        if len(text) > chars:
            text = text[:chars - 1].rstrip(" ,.;:—-") + "…"
        return text

    def center_fit(text, y, max_w, start_size, fill, bold=True, min_size=24):
        text = clean_limit(text, 80)
        size = start_size
        while size > min_size and _tw(d, text, _font(size, bold)) > max_w:
            size -= 2
        _ctext(d, W/2, y, text, _font(size, bold), fill)
        return size

    def paragraph_center(text, cy, max_w, size, fill, max_lines=2, bold=False, line_gap=7):
        text = clean_limit(text, 140)
        f = _font(size, bold)
        lines = _wrap(d, text, f, max_w)
        # If too many lines, step down twice before truncating.
        while len(lines) > max_lines and size > 22:
            size -= 2
            f = _font(size, bold)
            lines = _wrap(d, text, f, max_w)
        lines = lines[:max_lines]
        if len(_wrap(d, text, f, max_w)) > max_lines and lines:
            lines[-1] = clean_limit(lines[-1], max(8, len(lines[-1]) - 1))
        line_h = int(size * 1.18) + line_gap
        y = cy - (line_h * (len(lines) - 1)) / 2
        for ln in lines:
            _ctext(d, W/2, y, ln, f, fill)
            y += line_h
        return size

    def paragraph_left(text, x, y, max_w, size, fill, max_lines=2):
        text = clean_limit(text, 96)
        f = _font(size)
        lines = _wrap(d, text, f, max_w)
        while len(lines) > max_lines and size > 20:
            size -= 2
            f = _font(size)
            lines = _wrap(d, text, f, max_w)
        original_len = len(lines)
        lines = lines[:max_lines]
        if original_len > max_lines and lines:
            # Ellipsis inside the line, not outside the box.
            lines[-1] = (lines[-1][:max(8, len(lines[-1]) - 3)].rstrip(" ,.;:—-") + "…")
        yy = y
        for ln in lines:
            _ltext(d, x, yy, ln, f, fill)
            yy += int(size * 1.14)

    name = clean_limit(name or "Твоя карта", 24)
    archetype = clean_limit(archetype or "Личный архетип", 28)
    gift = clean_limit(gift or "видеть свою силу и превращать её в ясный путь", 82)
    shadow = clean_limit(shadow or "не жить по чужим ожиданиям и выбирать свой ритм", 82)
    essence = clean_limit(essence or "Твоя карта показывает личный стиль силы и роста.", 105)

    # Main glass frame
    d.rounded_rectangle((62, 82, W - 62, H - 88), radius=46,
                        fill=(255, 255, 255, 22), outline=(255, 255, 255, 60), width=2)

    # Header panel
    d.rounded_rectangle((100, 116, W - 100, 292), radius=34,
                        fill=(255, 255, 255, 34), outline=(255, 255, 255, 70), width=1)
    _ctext(d, W/2, 148, "КАРТА ЛИЧНОСТИ", _font(28, True), (226, 216, 255))
    center_fit(name, 199, W - 210, 46, (255, 252, 246), bold=True, min_size=30)
    center_fit(archetype, 254, W - 220, 44, (255, 226, 151), bold=True, min_size=28)

    # Triad mini cards
    labels = [("Солнце", sun or "—"), ("Луна", moon or "—"), ("Асцендент", asc or "—")]
    x0, gap, bw, bh = 104, 22, 276, 124
    for idx, (lab, val) in enumerate(labels):
        x = x0 + idx * (bw + gap)
        d.rounded_rectangle((x, 330, x + bw, 330 + bh), radius=25,
                            fill=(255,255,255,28), outline=(255,255,255,62), width=1)
        _ctext(d, x + bw/2, 368, lab, _font(23, True), (218, 209, 250))
        # local center-fit
        val = clean_limit(val, 16)
        vfs = 34
        while vfs > 24 and _tw(d, val, _font(vfs, True)) > bw - 42:
            vfs -= 2
        _ctext(d, x + bw/2, 416, val, _font(vfs, True), (255, 252, 246))

    # Central glyph with large breathing space
    cx = W / 2
    d.ellipse((cx-108, 500, cx+108, 716), fill=(255, 226, 140, 20), outline=(255, 224, 160, 70), width=3)
    d.ellipse((cx-72, 536, cx+72, 680), fill=(255,255,255,20), outline=(255,255,255,54), width=2)
    glyph = _zod_glyph(sun) if sun else "✦"
    _ctext(d, cx, 610, glyph, _font(86, True), (255, 238, 188))

    # Essence quote box
    d.rounded_rectangle((116, 744, W-116, 856), radius=28,
                        fill=(255,255,255,28), outline=(255,255,255,58), width=1)
    paragraph_center(essence, 800, W-300, 25, (255, 248, 232), max_lines=2, bold=True)

    def info_box(y, label, text, accent):
        h = 134
        d.rounded_rectangle((116, y, W-116, y+h), radius=28,
                            fill=(255,255,255,28), outline=(255,255,255,58), width=1)
        _ltext(d, 150, y+31, label, _font(23, True), accent)
        paragraph_left(text, 150, y+72, W-300, 24, (255,252,246), max_lines=2)

    info_box(894, "СУПЕРСИЛА", gift, (152, 235, 190))
    info_box(1048, "ТЕНЬ / ТОЧКА РОСТА", shadow, (255, 198, 128))
    _watermark(img)
    return _finish(img)
