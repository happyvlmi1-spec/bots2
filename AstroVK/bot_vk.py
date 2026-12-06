# -*- coding: utf-8 -*-
"""ASTRO — бот в ВКонтакте с оплатой через VK Pay.

Логика полностью повторяет AstroMX (бот для мессенджера MAX): натальные карты,
совместимость, послание дня, прогнозы, инструменты, подписка, рефералка — но:

• Транспорт: VK Bot Long Poll API (vk_api.VkAPI), кнопки — callback-клавиатуры VK.
• Оплата: VK Pay (кнопка action.type="vk_pay", способ «перевод на приложение»).
  После оплаты VK присылает событие message_action {type:"pay_service"},
  мы перепроверяем платёж методом payments.get и выдаём доступ.
• База: ОБЩАЯ для Telegram-, MAX- и VK-ботов (SHARED_DB_PATH в .env у всех
  трёх должен указывать на один и тот же файл). Прогнозы, открытые разборы и
  подписки хранятся в общей базе + общий AI-кэш по content_hash — поэтому
  одному и тому же человеку везде приходит ОДИНАКОВЫЙ прогноз.

Запуск:  python bot_vk.py
Перед запуском заполните .env (см. .env.example).
"""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import signal
import sys
from contextlib import suppress
from urllib.parse import urlencode

from dotenv import load_dotenv

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared"))
load_dotenv()

import ai          # noqa: E402
import content     # noqa: E402
import db          # noqa: E402
import engine      # noqa: E402
import extras      # noqa: E402
import geo         # noqa: E402
import interpret   # noqa: E402
import media       # noqa: E402
from vk_api import VkAPI, text_keyboard, vk_pay_keyboard  # noqa: E402

TOKEN = os.getenv("VK_GROUP_TOKEN", "").strip()
GROUP_ID = os.getenv("VK_GROUP_ID", "").strip()
VK_PAY_APP_ID = os.getenv("VK_PAY_APP_ID", "").strip()
ADMIN = int(os.getenv("VK_ADMIN_ID", os.getenv("ADMIN_ID", "0")) or 0)
DB = os.getenv("SHARED_DB_PATH", os.getenv("DB_PATH", "astro_shared.db"))

PRICE_NATAL = int(os.getenv("PRICE_NATAL", "199"))
PRICE_SYNASTRY = int(os.getenv("PRICE_SYNASTRY", "149"))
PRICE_SUB = int(os.getenv("PRICE_SUB", "299"))
SUB_DAYS = int(os.getenv("SUB_DAYS", "30"))
CREDITS_NATAL = int(os.getenv("CREDITS_NATAL", "10"))
CREDITS_SYN = int(os.getenv("CREDITS_SYN", "15"))
FREE_SIGNDAY_DAYS = int(os.getenv("FREE_SIGNDAY_DAYS", "7"))
ASK_FREE_PER_DAY = int(os.getenv("ASK_FREE_PER_DAY", "1"))
DAILY = int(os.getenv("DAILY_HOUR_UTC", "6"))
REACT_HOUR = int(os.getenv("REACT_HOUR_UTC", "15"))
PARTNER_HOUR = int(os.getenv("PARTNER_HOUR_UTC", str((DAILY + 8) % 24)))
ASTROLOGER_PRICE = os.getenv("ASTROLOGER_PRICE", "1999₽")
ASTROLOGER_URL = os.getenv("ASTROLOGER_URL", "").strip()
ASTRO_Q_PER_DAY = int(os.getenv("ASTRO_Q_PER_DAY", "5"))

NATAL_DESC = (
    "Это только схема твоей натальной карты. В полном разборе ты наконец поймёшь себя:\n\n"
    "• почему тебя тянет к одним людям и отталкивает от других\n"
    "• в чём твоя настоящая сила — и где ты сам себе мешаешь\n"
    "• деньги, любовь, работа, предназначение — по всем 10 планетам, домам и аспектам\n"
    "• что с этим делать прямо сейчас, простым языком, без знания астрологии\n\n"
    "Детальный разбор лично про тебя, без шаблонов. Открывается один раз — остаётся навсегда."
)
SYN_DESC = (
    "В полном разборе вы увидите пару насквозь:\n\n"
    "• почему вас вообще свело — и что держит вместе\n"
    "• честный процент совместимости по любви, страсти, быту и деньгам\n"
    "• ваши роли в паре и как вы влияете друг на друга\n"
    "• кармические задачи: зачем вы встретились на самом деле\n"
    "• куда движутся отношения — и что их укрепит\n"
    "• конкретные советы для этой пары простым языком\n\n"
    "Написано лично про вас двоих, без шаблонов. Открывается один раз — остаётся навсегда."
)


def _streak_rewards():
    out = []
    for part in os.getenv("STREAK_REWARDS", "3:credits:1,7:credits:2,30:sub:7").replace(";", ",").split(","):
        try:
            m, k, a = part.split(":")
            m = int(m); a = int(a)
        except Exception:
            continue
        if m > 0 and a > 0 and k in ("credits", "sub"):
            out.append((m, k, a))
    return sorted(out) or [(3, "credits", 1), (7, "credits", 2), (30, "sub", 7)]


STREAK_REWARDS = _streak_rewards()
STREAK_MILESTONES = tuple(sorted(set([3, 7, 14, 30, 60, 100, 200, 365] + [x[0] for x in STREAK_REWARDS])))

logging.basicConfig(level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
                    format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("astro-vk")

api: VkAPI = None
states = {}
stop = asyncio.Event()
link_cache = {}   # user_id -> временная ссылка compat


def B(t, p):
    return (t, p)


def L(t, u):
    return (t, u, "link")


def menu():
    return [
        [B("🌟 Натальная карта", "natal"), B("🪞 Карта личности", "personality")],
        [B("💞 Совместимость", "partners"), B("✨ Послание дня", "day")],
        [B("🔮 Прогнозы", "forecasts"), B("🧩 Инструменты", "tools")],
        [B("⭐ Подписка ASTRO — " + str(PRICE_SUB) + " ₽", "subscription")],
        [B("✍️ Личный разбор астролога", "human")],
        [B("🎁 Пригласить друзей", "invite"), B("👤 Профиль", "profile")],
    ]


def back():
    return [[B("⬅️ Главное меню", "menu")]]


async def send(i, t, rows=None):
    kb = text_keyboard(rows) if rows else None
    return await api.chunks(i, t, kb)


async def show_menu(i):
    await send(i, "✨ **ASTRO для ВКонтакте**\n\nНатальные карты, совместимость и персональные прогнозы.", menu())


# ---------- VK Pay ----------

def pay_keyboard(price, payload):
    """Клавиатура VK Pay; если VK_PAY_APP_ID не задан — fallback: ссылка на
    внешнюю оплату (PAYMENT_URL) или кнопка «написать админу»."""
    if VK_PAY_APP_ID:
        return vk_pay_keyboard(price, payload, VK_PAY_APP_ID)
    url = os.getenv("PAYMENT_URL", "").strip()
    rows = []
    if url:
        sep = "&" if "?" in url else "?"
        rows.append([L("💳 Оплатить %d ₽" % int(price), url + sep + urlencode({"ref": payload}))])
    if ASTROLOGER_URL:
        rows.append([L("✍️ Написать астрологу", ASTROLOGER_URL)])
    rows += back()
    return text_keyboard(rows)


async def offer(i, service, ref, title, price, description=""):
    """Paywall: показываем товар и кнопку оплаты VK Pay."""
    body = "🔒 **" + title + "**"
    if description:
        body += "\n\n" + description
    body += "\n\nСтоимость: **%d ₽**" % price
    if not VK_PAY_APP_ID:
        body += "\n\nПосле оплаты отправь подтверждение администратору — доступ будет открыт в профиле."
    kb = pay_keyboard(price, "%s|%s|%d" % (service, ref, price))
    await api.send(i, body, kb)


async def handle_payment_event(user_id, transaction_id, payload_raw):
    """Событие message_action type=pay_service: проверяем платёж и выдаём доступ."""
    service = ref = ""
    price = 0
    with suppress(Exception):
        d = json.loads(payload_raw) if payload_raw else {}
        cmd = d.get("command", "")
        parts = cmd.split("|")
        service, ref = parts[0], parts[1]
        price = int(parts[2]) if len(parts) > 2 else 0
    if not service:
        return
    try:
        info = await api.payment_status(transaction_id)
        if int(info.get("status", -1)) != 1:
            log.warning("payment %s not paid: %s", transaction_id, info)
            return
        app_id = str(info.get("app_id", ""))
        if VK_PAY_APP_ID and app_id and app_id != VK_PAY_APP_ID:
            log.warning("payment %s from foreign app_id %s", transaction_id, app_id)
            return
        amount = int(info.get("amount", 0) or 0)  # копейки
    except Exception:
        log.exception("payments.get failed for %s", transaction_id)
        return
    db.record_vk_payment(str(transaction_id), user_id, service, ref, amount // 100, "paid")
    if service == "subscription":
        db.grant_sub(user_id, SUB_DAYS)
        await send(user_id, "✅ **Подписка ASTRO активна!** Спасибо за оплату 💜\n\n"
                            "Открыты: расширенное послание дня, транзиты, соляр, вопросы карте и мониторинг отношений.",
                   menu())
    elif service == "natal":
        db.grant_unlock(user_id, "natal", "self")
        await send(user_id, "✅ Оплата получена! Полный разбор натальной карты открыт 🌟",
                   [[B("🌟 Открыть разбор", "full")], *back()])
    elif service == "syn":
        db.grant_unlock(user_id, "syn", ref)
        await send(user_id, "✅ Оплата получена! Полный разбор совместимости открыт 💞",
                   [[B("💞 Открыть разбор", "syn_" + str(ref))], *back()])
    else:
        db.grant_unlock(user_id, service, ref)
        await send(user_id, "✅ Оплата получена, доступ открыт.", back())
    log.info("VK Pay ok: user=%s tx=%s %s:%s", user_id, transaction_id, service, ref)


# ---------- регистрация / старт ----------

async def start_user(i, first_name="", ref_payload=""):
    ref = other = None
    if ref_payload.startswith("ref_"):
        with suppress(Exception):
            ref = int(ref_payload[4:])
    if ref_payload.startswith("compat_"):
        with suppress(Exception):
            other = int(ref_payload[7:])
            ref = other
    if ref == i:
        ref = None
    if other == i:
        other = None
    res = db.upsert_user(i, None, (first_name or "Друг")[:48], ref, platform="vk")
    if res.get("created") and res.get("referred_by"):
        r = res["referred_by"]
        db.add_referral_credit(r, 1)
        with suppress(Exception):
            await send(r, "🎉 По твоей ссылке пришёл новый друг! +1 бонус 🎟️\n\n"
                          "Теперь послание дня будет приходить тебе автоматически.")
    if other:
        db.set_pending_compat(i, other)
    if db.birth(i):
        await show_menu(i)
        await offer_pending_compat(i)
    else:
        await send(i, "🌌 Привет! Сначала заполним данные рождения.",
                   [[B("📝 Заполнить данные", "edit")]])


async def begin_birth(i):
    states[i] = {"flow": "birth", "step": "date", "data": {}}
    await send(i, "📅 Дата рождения — **ДД.ММ.ГГГГ**:")


def pdate(s):
    m = re.match(r"^\s*(\d{1,2})[.\-/ ](\d{1,2})[.\-/ ](\d{4})\s*$", s)
    if not m:
        return
    d, mo, y = map(int, m.groups())
    try:
        v = dt.date(y, mo, d)
    except ValueError:
        return
    return (y, mo, d) if 1900 <= y <= dt.date.today().year and v <= dt.date.today() else None


def ptime(s):
    s = s.lower().strip()
    if s in ("не знаю", "-", "пропустить"):
        return (12.0, False)
    m = re.match(r"^(\d{1,2})[:.](\d{2})$", s)
    if not m:
        return
    h, mi = map(int, m.groups())
    return (h + mi / 60, True) if h < 24 and mi < 60 else None


async def birth_input(i, s):
    q = states[i]
    d = q["data"]
    if q["step"] == "date":
        v = pdate(s)
        if not v:
            return await send(i, "Пример: **17.05.1995**")
        d["y"], d["m"], d["d"] = v
        q["step"] = "time"
        return await send(i, "🕐 Время **ЧЧ:ММ** или **не знаю**:")
    if q["step"] == "time":
        v = ptime(s)
        if not v:
            return await send(i, "Пример: **10:30** или **не знаю**")
        d["h"], d["known"] = v
        q["step"] = "city"
        return await send(i, "🌍 Город рождения:")
    place = await geo.geocode(s)
    if not place:
        return await send(i, "Город не найден. Попробуйте крупный ближайший город.")
    off = geo.offset_hours(place.get("tz") or "UTC", d["y"], d["m"], d["d"], d["h"])
    db.set_birth(i, d["y"], d["m"], d["d"], d["h"], off, place["lat"], place["lon"],
                 place["label"], place.get("tz"), d["known"])
    states.pop(i, None)
    await send(i, "✅ Данные сохранены.")
    await natal(i)
    await offer_pending_compat(i)


async def need(i):
    b = db.birth(i)
    if not b:
        await send(i, "Сначала заполните данные рождения.", [[B("📝 Заполнить", "edit")]])
    return b


# ---------- стрики ----------

def streak_progress(count):
    for m, _, _ in STREAK_REWARDS:
        if count < m:
            return "🔥 " + ("■" * count) + ("□" * (m - count)) + "  " + str(count) + "/" + str(m) + " до подарка"
    return ""


def grant_streak(uid, milestone):
    for m, k, a in STREAK_REWARDS:
        if m != milestone:
            continue
        if k == "sub":
            db.grant_sub(uid, a)
            return "🎁 " + str(m) + " дней подряд — дарю " + str(a) + " дн. подписки ASTRO!"
        db.add_referral_credit(uid, a)
        return "🎁 " + str(m) + " дней подряд — держи +" + str(a) + " бонус 🎟️!"
    return ""


# ---------- послание дня ----------

def day_unlocked(i):
    return (i == ADMIN or db.has_unlock(i, "natal", "self") or db.is_sub(i)
            or db.referrals(i) >= 1 or db.signday_free_window(i, FREE_SIGNDAY_DAYS))


async def day_message(i, automatic=False):
    b = await need(i)
    if not b:
        return False
    unlocked = day_unlocked(i)
    used = db.signday_used_free(i)
    if not unlocked and used:
        link = invite_link(i)
        rows = [[B("🌟 Открыть полный разбор", "natal")], *back()]
        await send(i, "🔒 **Послание дня**\n\nБесплатный период закончился. Пригласи хотя бы одного друга "
                      "или открой полный разбор натальной карты.\n\nТвоя ссылка:\n" + link, rows)
        return False
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c) + "\n\n" + extras.transit_facts(c)
    mode = "extended" if db.is_sub(i) else "brief"
    daykey = dt.date.today().isoformat()
    ck = "day:" + str(i) + ":" + daykey + ":" + mode
    kind = "day-" + mode + ":" + str(b)
    body = db.cache_get(ck) or ""
    if not body and (ai.enabled() or getattr(ai, "cheap_enabled", lambda: False)()):
        gen = (lambda: ai.day_extended(facts)) if db.is_sub(i) else (lambda: ai.day_brief(facts))
        with suppress(Exception):
            body = await ai.cached_generate(ck, facts, gen, kind=kind)
    if not body and not automatic:
        body = engine.daily_horoscope(c, full=db.is_sub(i))
    if not body:
        return False
    today = dt.date.today().isoformat()
    st = db.touch_streak(i, today, STREAK_MILESTONES)
    lines = []
    if st["advanced"]:
        lines.append("🔥 Стрик: " + str(st["count"]) + " дней подряд!" +
                     (" Личный рекорд 🏆" if st["count"] >= 2 and st["count"] == st["best"] else ""))
    if st["milestone"]:
        gift = grant_streak(i, st["milestone"])
        if gift:
            lines.append(gift)
    prog = streak_progress(st["count"])
    if prog:
        lines.append(prog)
    if not unlocked and not used:
        db.mark_signday_free(i)
    note = ""
    if db.signday_free_window(i, FREE_SIGNDAY_DAYS) and not (
            db.has_unlock(i, "natal", "self") or db.is_sub(i) or db.referrals(i) >= 1):
        note = ("\n\n🎁 Первые " + str(FREE_SIGNDAY_DAYS) +
                " дней послание приходит автоматически. Потом пригласи друга или открой полный разбор.")
    await send(i, "✨ **Послание дня**\n\n" + (("\n".join(lines) + "\n\n") if lines else "") + body + note, back())
    return True


# ---------- рефералка / совместимость по ссылке ----------

def invite_link(i):
    return public_invite_link(i)


def public_invite_link(i):
    base = os.getenv("VK_BOT_LINK", "").strip() or "https://vk.me/" + (os.getenv("VK_SHARE_NAME", "").strip() or "astrobot")
    return base + "?ref_" + str(i)


async def compat_link(i):
    if not await need(i):
        return
    base = os.getenv("VK_BOT_LINK", "").strip() or "https://vk.me/" + (os.getenv("VK_SHARE_NAME", "").strip() or "astrobot")
    link = base + "?compat_" + str(i)
    rows = [[L("📤 Отправить другу", link)]] if link.startswith("http") else []
    rows += back()
    await send(i, "💞 **Совместимость по ссылке**\n\nОтправь эту ссылку другу или партнёру. После заполнения "
                  "данных бот рассчитает вашу совместимость и добавит вас друг другу.\n\n" + link, rows)


async def offer_pending_compat(i):
    other = db.pop_pending_compat(i)
    if not other:
        return
    if not db.birth(other):
        return await send(i, "Тот, кто прислал ссылку, ещё не заполнил данные рождения.")
    u = db.get_user(other) or {}
    await send(i, "💞 Тебя пригласили проверить совместимость с " + (u.get("name") or "другом") + "!",
               [[B("💞 Рассчитать", "compat_with_" + str(other))]])


async def run_user_compat(i, other):
    b1, b2 = db.birth(i), db.birth(other)
    if not b1 or not b2:
        return await send(i, "Не хватает данных рождения у одного из пользователей.", back())
    A, Z = await asyncio.gather(asyncio.to_thread(engine.build_chart, b1),
                                asyncio.to_thread(engine.build_chart, b2))
    r = engine.synastry(A, Z)
    u1 = db.get_user(i) or {}
    u2 = db.get_user(other) or {}
    n1 = u1.get("name") or "Ты"
    n2 = u2.get("name") or "Друг"
    db.save_compat(i, other, n2, r["overall"])
    db.save_compat(other, i, n1, r["overall"])
    db.ensure_user_partner(i, other)
    db.ensure_user_partner(other, i)
    try:
        png = await asyncio.to_thread(media.compat_card_png, n1, n2, r["overall"], r["verdict"], "VK", r["themes"])
        await api.send_doc(i, png, "Совместимость " + n1 + " × " + n2)
    except Exception:
        log.exception("compat link card")
    await send(i, "💞 Совместимость с " + n2 + ": **" + str(r["overall"]) + "%** " + engine._bar(r["overall"]),
               [[B("🏆 Мой топ", "compat_top")], [B("💞 Полный разбор пары", "partners")], [B("⬅️ Меню", "menu")]])
    with suppress(Exception):
        await send(other, "💞 " + n1 + " проверил совместимость с тобой — **" + str(r["overall"]) +
                   "%**. Теперь " + n1 + " добавлен в твой список совместимостей.",
                   [[B("🏆 Мой топ", "compat_top")], [B("👥 Мои люди", "partners")]])


# ---------- натальная карта ----------

async def natal(i):
    b = await need(i)
    if not b:
        return
    await send(i, "🌌 Строю карту…")
    c = await asyncio.to_thread(engine.build_chart, b)
    u = db.get_user(i) or {}
    n = u.get("name") or "Твоя карта"
    facts = engine.chart_facts(c)
    phrase = "Твоя космическая формула"
    if ai.enabled():
        with suppress(Exception):
            phrase = (await ai.personality_phrase(facts)) or phrase
    try:
        png = await asyncio.to_thread(media.natal_card_png, n, c["sun"]["sign"], c["moon"]["sign"],
                                      (c.get("asc") or {}).get("sign", "—"), phrase, "VK")
        await api.send_doc(i, png, "Натальная карта " + n)
    except Exception:
        log.exception("card")
    opened = i == ADMIN or db.has_unlock(i, "natal", "self")
    if opened:
        text = "Карта рассчитана. Полный персональный AI-разбор открыт."
    else:
        teaser = ""
        if ai.enabled():
            with suppress(Exception):
                teaser = await ai.natal_teaser(facts)
        text = (("✨ " + teaser + "\n\n") if teaser else "") + NATAL_DESC
    rows = [[B("📚 Полный AI-разбор" if opened else "🔓 Полный разбор — " + str(PRICE_NATAL) + " ₽", "full"),
             B("🌀 Круг карты", "wheel")]]
    if not opened and db.referral_credits(i) >= CREDITS_NATAL:
        rows.append([B("🎟️ Открыть за " + str(CREDITS_NATAL) + " бонусов", "cred_natal")])
    rows += [[B("🪞 Карта личности", "personality"), B("📄 PDF", "pdf")],
             [B("❓ Вопрос карте", "ask")], [B("⬅️ Меню", "menu")]]
    await send(i, text, rows)


async def full(i):
    if i != ADMIN and not db.has_unlock(i, "natal", "self"):
        return await offer(i, "natal", "self", "Полный разбор натальной карты", PRICE_NATAL, NATAL_DESC)
    b = await need(i)
    if not b:
        return
    if not ai.enabled():
        return await send(i, "⚠️ Персональный AI-разбор временно недоступен: проверь AI_API_KEY и AI_MODEL.", back())
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c)
    key = "natal:full:" + str(i) + ":" + str(b)
    cached = db.cache_get(key)
    sections = None
    if cached:
        with suppress(Exception):
            sections = json.loads(cached)
    if not sections:
        await send(i, "🔮 Анализирую всю карту: планеты, дома и аспекты. Это может занять несколько минут…")
        sections = await ai.natal_reading(facts)
        if sections:
            db.cache_set(key, json.dumps(sections, ensure_ascii=False),
                         ai.content_hash("natal:full", facts))
    if not sections:
        return await send(i, "⚠️ AI сейчас не собрал разбор. Доступ сохранён — попробуй открыть его позже.", back())
    for part in sections:
        await send(i, part)
    await send(i, content.DISCLAIMER,
               [[B("💕 Любовь", "ng_love"), B("💼 Реализация", "ng_career")],
                [B("🧠 Характер", "ng_mind"), B("🌙 Эмоции", "ng_soul")],
                [B("🧿 Карма", "ng_karma")],
                [B("📄 PDF", "pdf"), B("⬅️ Меню", "menu")]])


async def natal_group(i, key):
    if i != ADMIN and not db.has_unlock(i, "natal", "self"):
        return await offer(i, "natal", "self", "Полный разбор натальной карты", PRICE_NATAL, NATAL_DESC)
    b = await need(i)
    if not b:
        return
    if not ai.enabled():
        return await send(i, "⚠️ AI временно недоступен.", back())
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c)
    ck = "natal:group:" + str(i) + ":" + key + ":" + str(b)
    text = db.cache_get(ck)
    if not text:
        text = await ai.cached_generate(ck, facts, lambda: ai.natal_group(facts, key),
                                        kind="natal:group:" + key)
    await send(i, text or "⚠️ Не получилось собрать этот раздел. Попробуй позже.", back())


async def wheel(i):
    b = await need(i)
    if not b:
        return
    c = await asyncio.to_thread(engine.build_chart, b)
    png = await asyncio.to_thread(media.chart_wheel_png, c, "Натальная карта", (db.get_user(i) or {}).get("name", ""))
    await api.send_doc(i, png, "Круг натальной карты")
    await send(i, "🌀 Круг твоей карты во вложении.", back())


async def pdf(i):
    if i != ADMIN and not db.has_unlock(i, "natal", "self"):
        return await offer(i, "natal", "self", "PDF натальной карты", PRICE_NATAL, NATAL_DESC)
    b = await need(i)
    if not b:
        return
    await send(i, "📄 Собираю PDF…")
    c = await asyncio.to_thread(engine.build_chart, b)
    data = await asyncio.to_thread(media.reading_pdf_bytes, "Натальная карта", engine.natal_pages(c),
                                   (db.get_user(i) or {}).get("name", ""), c)
    if data:
        await api.send_doc(i, data, "Натальная карта (PDF)", ext="pdf", mime="application/pdf")
        await send(i, "📄 Готово — PDF во вложении.", back())


async def personality(i):
    b = await need(i)
    if not b:
        return
    if not ai.enabled():
        return await send(i, "⚠️ Карта личности временно недоступна: настрой AI_API_KEY и AI_CHEAP_KEY.", back())
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c)
    key = "personality:" + str(i) + ":" + str(b)
    data = None
    raw = db.cache_get(key)
    if raw:
        with suppress(Exception):
            data = json.loads(raw)
    if not data:
        await send(i, "🪞 Собираю твою карту личности…")
        data = await ai.personality_card_bits(facts)
        if data:
            db.cache_set(key, json.dumps(data, ensure_ascii=False), ai.content_hash("personality", facts))
    if not data:
        return await send(i, "⚠️ Не удалось собрать карту личности. Проверь AI_CHEAP_KEY.", back())
    u = db.get_user(i) or {}
    png = await asyncio.to_thread(media.personality_card_png, u.get("name") or "", c["sun"]["sign"],
                                  c["moon"]["sign"], (c.get("asc") or {}).get("sign", ""),
                                  data.get("archetype", ""), data.get("gift", ""), data.get("shadow", ""),
                                  "VK", data.get("essence", ""))
    if png:
        await api.send_doc(i, png, "Карта личности")
        await send(i, "🪞 Твоя карта личности во вложении.", back())


# ---------- профиль / партнёры ----------

async def profile(i):
    u = db.get_user(i) or {}
    b = db.birth(i)
    t = f"👤 **{u.get('name') or 'Профиль'}**"
    if b:
        t += f"\n\n📅 {b['day']:02d}.{b['month']:02d}.{b['year']}\n🌍 {u.get('city') or '—'}"
    t += "\n\n⭐ Подписка: " + (
        "активна до " + dt.datetime.fromtimestamp(db.sub_until(i), dt.timezone.utc).strftime("%d.%m.%Y")
        if db.is_sub(i) else ("открыто администратору" if i == ADMIN else "не активна"))
    si = db.streak_info(i)
    t += ("\n🎁 Приглашено друзей: " + str(db.referrals(i)) +
          "\n🎟️ Бонусы: " + str(db.referral_credits(i)) +
          "\n🔥 Стрик: " + str(si["count"]) + " (рекорд " + str(si["best"]) + ")")
    await send(i, t, [[B("⭐ Подписка — " + str(PRICE_SUB) + " ₽", "subscription")],
                      [B("✏️ Изменить данные", "edit")],
                      [B("🔔 Послания вкл/выкл", "daily_toggle")],
                      [B("⬅️ Меню", "menu")]])


async def partners(i):
    if not await need(i):
        return
    rows = ([[B("➕ Добавить человека", "add_partner"), B("🔗 Сравнить по ссылке", "compat_link")],
             [B("🏆 Мой топ", "compat_top")]] +
            [[B("💞 " + p["name"], "syn_" + str(p["id"]))] for p in db.partners(i)[:12]] + back())
    await send(i, "💞 **Совместимость**", rows)


async def add_partner(i):
    states[i] = {"flow": "partner", "step": "name", "data": {}}
    await send(i, "Как зовут человека?")


async def partner_input(i, s):
    q = states[i]
    d = q["data"]
    st = q["step"]
    if st == "name":
        d["name"] = s[:48]
        q["step"] = "date"
        return await send(i, "📅 Дата — **ДД.ММ.ГГГГ**:")
    if st == "date":
        v = pdate(s)
        if not v:
            return await send(i, "Пример: **02.08.1993**")
        d["y"], d["m"], d["d"] = v
        q["step"] = "time"
        return await send(i, "🕐 Время или **не знаю**:")
    if st == "time":
        v = ptime(s)
        if not v:
            return await send(i, "Пример: **09:15**")
        d["h"], d["known"] = v
        q["step"] = "city"
        return await send(i, "🌍 Город:")
    p = await geo.geocode(s)
    if not p:
        return await send(i, "Город не найден.")
    off = geo.offset_hours(p.get("tz") or "UTC", d["y"], d["m"], d["d"], d["h"])
    pid = db.add_partner(i, d["name"], d["y"], d["m"], d["d"], d["h"], off, p["lat"], p["lon"],
                         p["label"], p.get("tz"))
    states.pop(i, None)
    await syn(i, pid)


async def syn(i, pid):
    p = db.partner(pid)
    b = await need(i)
    if not p or p["owner_id"] != i or not b:
        return
    await send(i, "💞 Сравниваю карты…")
    a, z = await asyncio.gather(asyncio.to_thread(engine.build_chart, b),
                                asyncio.to_thread(engine.build_chart, db.partner_birth(p)))
    result = engine.synastry(a, z)
    n = (db.get_user(i) or {}).get("name") or "Ты"
    db.save_compat(i, pid, p["name"], result["overall"])
    try:
        png = await asyncio.to_thread(media.compat_card_png, n, p["name"], result["overall"],
                                      result["verdict"], "VK", result["themes"])
        await api.send_doc(i, png, "Совместимость " + n + " × " + p["name"])
    except Exception:
        log.exception("compat")
    opened = i == ADMIN or db.has_unlock(i, "syn", str(pid))
    if opened:
        return await syn_full(i, pid)
    teaser = ""
    if ai.enabled():
        with suppress(Exception):
            teaser = await ai.compat_teaser(engine.synastry_aspects_facts(result, n, p["name"]), n, p["name"])
    body = (("✨ " + teaser + "\n\n") if teaser else "") + SYN_DESC
    rows = [[B("🔓 Полный AI-разбор пары — " + str(PRICE_SYNASTRY) + " ₽", "syn_buy_" + str(pid))]]
    if db.referral_credits(i) >= CREDITS_SYN:
        rows.append([B("🎟️ Открыть за " + str(CREDITS_SYN) + " бонусов", "cred_syn_" + str(pid))])
    rows += [[B("💞 Сделать основным", "main_" + str(pid))],
             [B("👥 Мои люди", "partners")], [B("⬅️ Меню", "menu")]]
    await send(i, body, rows)


async def syn_full(i, pid):
    if i != ADMIN and not db.has_unlock(i, "syn", str(pid)):
        return await offer(i, "syn", str(pid), "Полный разбор совместимости", PRICE_SYNASTRY, SYN_DESC)
    p = db.partner(pid)
    b = await need(i)
    if not p or p["owner_id"] != i or not b:
        return
    if not ai.enabled():
        return await send(i, "⚠️ Персональный AI-разбор пары временно недоступен.", back())
    n = (db.get_user(i) or {}).get("name") or "Ты"
    pb = db.partner_birth(p)
    key = "compat:" + str(i) + ":" + str(pid) + ":" + str(b) + ":" + str(pb)
    data = None
    raw = db.cache_get(key)
    if raw:
        data = ai.compat_from_cache(raw)
    if not data:
        await send(i, "💞 Разбираю вашу пару по аспектам и сферам…")
        a, z = await asyncio.gather(asyncio.to_thread(engine.build_chart, b),
                                    asyncio.to_thread(engine.build_chart, pb))
        synr = engine.synastry(a, z)
        data = await ai.compat_full_reading(engine.synastry_aspects_facts(synr, n, p["name"]), n, p["name"])
        if data and data.get("raw"):
            db.cache_set(key, data["raw"])
    if not data or not data.get("sections"):
        return await send(i, "⚠️ AI сейчас не собрал разбор пары. Доступ сохранён — попробуй позже.", back())
    if data.get("overall") is not None:
        await send(i, "💞 " + n + " × " + p["name"] + " — совместимость " + str(data["overall"]) + "%")
    for part in data["sections"]:
        await send(i, part)
    await send(i, "Готово ✨", [[B("💞 Сделать основным", "main_" + str(pid))],
                                [B("👥 Мои люди", "partners")], [B("⬅️ Меню", "menu")]])


async def redeem_credits(i, kind, ref):
    cost = CREDITS_NATAL if kind == "natal" else CREDITS_SYN
    res = db.spend_credits_for_unlock(i, kind, ref, cost)
    if res.get("ok"):
        await send(i, "🎟️ Доступ открыт за бонусы! Осталось: " + str(res.get("credits", 0)),
                   [[B("🌟 Открыть разбор", "full" if kind == "natal" else "syn_" + str(ref))], *back()])
    elif res.get("reason") == "already":
        await send(i, "Этот разбор уже открыт.", back())
    else:
        await send(i, "Бонусов пока не хватает. Нужно " + str(cost) + ", сейчас " + str(res.get("credits", 0)) + ".",
                   [[B("🎁 Пригласить друзей", "invite")], [B("⬅️ Меню", "menu")]])


# ---------- прогнозы / инструменты ----------

async def forecasts(i):
    await send(i, "🔮 **Прогнозы и сферы**",
               [[B("☀️ Сегодня", "day")], [B("🪐 Транзиты", "transit"), B("📅 Неделя", "week")],
                [B("🌞 Соляр", "solar")],
                [B("💕 Любовь", "sp_love"), B("💰 Деньги", "sp_money")],
                [B("💼 Работа", "sp_work"), B("⚡ Энергия", "sp_health")], [B("⬅️ Меню", "menu")]])


async def forecast(i, k):
    if k == "day":
        return await day_message(i)
    if k in ("week", "transit") and i != ADMIN and not db.has_unlock(i, "natal", "self"):
        return await offer(i, "natal", "self", "Полный доступ к прогнозам", PRICE_NATAL, NATAL_DESC)
    if k == "solar" and i != ADMIN and not db.is_sub(i):
        return await subscription(i)
    b = await need(i)
    if not b:
        return
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c) + "\n\n" + extras.transit_facts(c)
    await send(i, "🔭 Сверяю транзиты…")
    today = dt.date.today()
    period = ((str(today.isocalendar().year) + "-W" + str(today.isocalendar().week)) if k == "week"
              else (str(today.year) if k == "solar" else today.isoformat()))
    ck = "forecast:" + str(i) + ":" + k + ":" + period + ":" + str(b)
    t = db.cache_get(ck)
    if not t:
        if k == "transit":
            gen = (lambda: ai.transit_reading(facts)) if ai.enabled() else None
            t = (await gen() if gen else None) or extras.transit_text_fallback(c)
        elif k == "week":
            parts = (await ai.week_reading(facts)) if ai.enabled() else None
            t = "\n\n".join(parts) if isinstance(parts, list) else (parts or engine.daily_horoscope(c, full=True))
        else:
            moment, sc = await asyncio.to_thread(engine.solar_return_chart, b)
            parts = (await ai.solar_reading(engine.solar_facts(sc, moment, moment.year))) if ai.enabled() else None
            t = "\n\n".join(parts) if isinstance(parts, list) else (parts or engine.solar_teaser(sc, moment, moment.year))
        if t:
            db.cache_set(ck, t, ai.content_hash("forecast:" + k + ":" + period, facts))
    await send(i, t, back())


async def tools(i):
    await send(i, "🧩 **Инструменты**",
               [[B("🌙 Фаза Луны", "moon"), B("↩️ Ретрограды", "retro")],
                [B("🔢 Нумерология", "num"), B("♈ Совместимость знаков", "zcompat")],
                [B("📖 Словарь", "glossary"), B("👑 Сила планет", "dignities")],
                [B("❓ Вопрос карте", "ask")], [B("⬅️ Меню", "menu")]])


async def tool(i, k):
    if k == "moon":
        t = extras.moon_phase_text()
    elif k == "retro":
        t = extras.retro_text()
    elif k == "glossary":
        t = content.glossary_text()
    elif k == "dignities":
        b = await need(i)
        if not b:
            return
        c = await asyncio.to_thread(engine.build_chart, b)
        t = interpret.dignities_report(c, c.get("aspects"))
    else:
        b = await need(i)
        if not b:
            return
        t, _ = extras.life_path_text(b["year"], b["month"], b["day"])
        if ai.enabled():
            with suppress(Exception):
                n = await ai.numerology_reading(t)
                t = n or t
    if k in ("moon", "retro") and ai.enabled():
        with suppress(Exception):
            advice = await ai.tool_advice({"tool": k, "result": t})
            t += "\n\n✨ " + advice if advice else ""
    await send(i, t, back())


async def zcompat_begin(i):
    states[i] = {"flow": "zcompat"}
    await send(i, "♈ Напиши два знака через пробел. Например: **Телец Стрелец**")


async def zcompat_input(i, s):
    states.pop(i, None)
    parts = s.replace(",", " ").split()
    if len(parts) < 2:
        return await send(i, "Нужно два знака. Например: **Телец Стрелец**", back())
    result = extras.zodiac_compat(parts[0].title(), parts[1].title())
    await send(i, result or "Не узнал знак. Напиши, например: **Телец Стрелец**", back())


async def set_main(i, pid):
    p = db.partner(pid)
    if not p or p["owner_id"] != i:
        return
    db.set_main_partner(i, pid)
    await send(i, "💞 " + p["name"] + " теперь основной человек. Ежедневный прогноз отношений включён.", back())


async def sphere(i, key):
    b = await need(i)
    if not b:
        return
    unlimited = i == ADMIN or db.has_unlock(i, "natal", "self") or db.is_sub(i)
    if not unlimited and not db.use_feature_today(i, "sphere", dt.date.today().isoformat(), ASK_FREE_PER_DAY):
        return await send(i, "На сегодня бесплатный разбор сферы исчерпан. Полный разбор натальной карты снимает лимиты.",
                          [[B("🌟 Открыть полную карту", "natal")], [B("⬅️ Меню", "menu")]])
    if not ai.enabled():
        return await send(i, "⚠️ AI временно недоступен.", back())
    c = await asyncio.to_thread(engine.build_chart, b)
    facts = engine.chart_facts(c)
    ck = "sphere:" + str(i) + ":" + key + ":" + str(b)
    text = await ai.cached_generate(ck, facts, lambda: ai.sphere_reading(facts, key),
                                    kind="sphere:" + key)
    await send(i, text or "⚠️ Не получилось собрать разбор. Попробуй позже.", back())


async def ask_begin(i):
    if i != ADMIN and not db.is_sub(i):
        return await subscription(i)
    day = dt.date.today().isoformat()
    used = db.feature_count(i, "astro_q", day)
    left = max(0, ASTRO_Q_PER_DAY - used)
    if i != ADMIN and left <= 0:
        return await send(i, "На сегодня лимит вопросов исчерпан. Новый лимит откроется завтра.", back())
    if await need(i):
        states[i] = {"flow": "ask"}
        await send(i, "❓ Задайте вопрос о своей карте. Осталось сегодня: " +
                   ("без ограничений" if i == ADMIN else str(left)))


async def ask_input(i, s):
    b = await need(i)
    states.pop(i, None)
    if not b:
        return
    day = dt.date.today().isoformat()
    reserved = False
    if i != ADMIN:
        if not db.use_feature_today(i, "astro_q", day, ASTRO_Q_PER_DAY):
            return await send(i, "На сегодня лимит вопросов исчерпан. Новый лимит откроется завтра.", back())
        reserved = True
    key = "ask:" + str(i) + ":" + day + ":" + str(b) + ":" + str(abs(hash(s.strip().lower())))
    ans = db.cache_get(key)
    if not ans:
        c = await asyncio.to_thread(engine.build_chart, b)
        ans = await ai.ask_answer(s, engine.chart_facts(c)) if ai.enabled() else None
        if ans:
            db.cache_set(key, ans)
    if not ans:
        if reserved:
            db.feature_dec(i, "astro_q", day)
        return await send(i, "ИИ временно не ответил. Попытка не списана — попробуйте позже.", back())
    left = max(0, ASTRO_Q_PER_DAY - db.feature_count(i, "astro_q", day)) if i != ADMIN else None
    await send(i, ans + ("\n\nОсталось вопросов сегодня: " + str(left) if left is not None else ""), back())


async def subscription(i):
    if db.is_sub(i) or i == ADMIN:
        return await send(i, "⭐ **Подписка ASTRO**\n\n✅ Подписка уже активна.", back())
    desc = ("Это не ещё один полный разбор натальной карты. Это режим, в котором бот каждый день помогает "
            "понимать себя в моменте: что сегодня включается, куда направить энергию и где не тратить силы впустую.\n\n"
            "Что входит в ASTRO:\n"
            "🌅 Расширенное послание дня — личная подсказка по твоей карте.\n"
            "🪐 Важные транзиты — когда небо задевает твои точки и что с этим делать.\n"
            "☀️ Соляр — карта личного года: темы, развилки и окна возможностей.\n"
            "💬 Вопросы по карте и выбору дат — до " + str(ASTRO_Q_PER_DAY) + " вопросов в день.\n"
            "💞 Мониторинг отношений — ежедневная подсказка по основному человеку.\n\n"
            "Подписка помогает каждый день принимать решения не вслепую.")
    await offer(i, "subscription", "self", "Подписка ASTRO на " + str(SUB_DAYS) + " дней", PRICE_SUB, desc)


async def human_offer(i):
    rows = []
    if ASTROLOGER_URL:
        rows.append([L("✍️ Написать астрологу", ASTROLOGER_URL)])
    rows += back()
    text = ("🔮 **Личный разбор от астролога**\n\n"
            "Бот считает настоящую натальную карту — но если хочешь разобрать себя глубже, вручную и с живым "
            "астрологом: глубокие связки, ответы на личные вопросы и нюансы, которые не уместить в автоматический "
            "разбор.\n\n🌟 Полный детальный разбор натальной карты — **" + ASTROLOGER_PRICE +
            "**.\nПишешь напрямую — получаешь персональный разбор и сопровождение.")
    await send(i, text, rows)


async def invite(i):
    link = public_invite_link(i)
    rows = [[L("📤 Открыть ссылку", link)]] if link.startswith("http") else []
    rows.append([B("🏆 Топ приглашений", "top")])
    rows += back()
    await send(i, "🎁 Ссылка приглашения:\n\n" + link + "\n\nПриглашено: " + str(db.referrals(i)), rows)


async def show_top(i):
    rows = db.top_referrals()
    lines = ["🏆 **Топ приглашений**", ""]
    for n, r in enumerate(rows, 1):
        lines.append(str(n) + ". " + (r.get("name") or r.get("username") or str(r["user_id"])) +
                     " — " + str(r["referral_count"]))
    await send(i, "\n".join(lines) if rows else "Пока никто не приглашал друзей.", back())


async def show_compat_top(i):
    rows = db.compat_top(i)
    lines = ["🏆 **Твои лучшие совместимости**", ""]
    for n, r in enumerate(rows, 1):
        lines.append(str(n) + ". " + r["other_name"] + " — " + str(r["score"]) + "%")
    await send(i, "\n".join(lines) if rows else "Пока нет рассчитанных совместимостей.", back())


async def help_text(i):
    await send(i, "**Команды**\n/start — запуск\n/menu — меню\n/me — профиль\n/invite — приглашение\n"
                 "/top — топ приглашений\n/signday — послание дня\n/glossary — словарь\n"
                 "/settime 6 — час рассылки UTC\n/daily_on и /daily_off — рассылка\n/whoami — твой VK ID", back())


# ---------- админ ----------

async def admin(i, s):
    if i != ADMIN:
        return False
    p = s.split()
    cmd = p[0]
    arg = " ".join(p[1:])
    if cmd == "/stats":
        x = db.stats()
        plat = ", ".join("%s: %d" % kv for kv in x["by_platform"].items())
        await send(i, f"📊 Пользователей всего: {x['users']}\nЛюдей в совместимости: {x['partners']}\nПо платформам: {plat}")
        return True
    if cmd == "/health":
        await send(i, "🩺 VK: OK\nБаза (общая): " + db.integrity() + "\nAI: " + ("настроен" if ai.enabled() else "не настроен") +
                   "\nVK Pay: " + ("подключён" if VK_PAY_APP_ID else "внешняя ссылка"))
        return True
    if cmd == "/ai_test":
        ok, detail = await ai.selftest()
        await send(i, detail)
        return True
    if cmd == "/backup":
        q = db.backup()
        with open(q, "rb") as f:
            await api.send_doc(i, f.read(), "Бэкап базы", ext="db", mime="application/octet-stream")
        return True
    if cmd == "/grant":
        if len(p) < 3:
            return await send(i, "Примеры:\n/grant 123 natal\n/grant 123 syn:5\n/grant 123 sub:30") or True
        target = int(p[1])
        item = p[2].lower()
        if item == "natal":
            db.grant_unlock(target, "natal", "self")
        elif item.startswith("syn:"):
            db.grant_unlock(target, "syn", item.split(":", 1)[1])
        elif item.startswith("sub"):
            db.grant_sub(target, int(item.split(":", 1)[1]) if ":" in item else SUB_DAYS)
        else:
            return await send(i, "Неизвестный тип доступа.") or True
        await send(i, "✅ Доступ выдан пользователю " + str(target))
        return True
    if cmd in ("/ban", "/unban") and len(p) > 1:
        db.set_banned(int(p[1]), cmd == "/ban")
        await send(i, "✅ Готово")
        return True
    if cmd == "/user" and len(p) > 1:
        u = db.get_user(int(p[1]))
        await send(i, str(u) if u else "Пользователь не найден")
        return True
    if cmd == "/broadcast" and arg:
        for x in db.targets("vk"):
            with suppress(Exception):
                await api.send(x, arg)
                await asyncio.sleep(.05)
        await send(i, "Рассылка завершена.")
        return True
    return False


# ---------- обработка событий VK ----------

def parse_payload(obj):
    """VK шлёт payload как JSON-строку {"command": "..."}."""
    with suppress(Exception):
        return json.loads(obj).get("command", "")
    return ""


async def on_message(obj):
    """obj — поле object события message_new из VK Long Poll API."""
    sender = obj.get("from_id") or 0
    peer = obj.get("peer_id") or 0
    if not sender or sender == int(GROUP_ID) or peer != sender:
        return  # только личные входящие
    s = (obj.get("text") or "").strip()
    ref_payload = ""
    with suppress(Exception):
        ref_payload = json.loads(obj.get("payload") or "{}").get("command", "")
    if ref_payload and not s:
        s = "/start " + ref_payload
    u = await api.call("users.get", user_ids=sender, fields="first_name")
    name = ""
    with suppress(Exception):
        name = u["users"][0].get("first_name") or ""
    db.upsert_user(sender, None, name or None, platform="vk")
    if not i_ok(sender):
        return
    await on_text(sender, s)


def i_ok(uid):
    u = db.get_user(uid)
    return not (u and u.get("banned"))


async def on_text(i, s):
    if not s:
        return
    first = s.split()
    cmd = first[0].lower() if first else ""
    db.upsert_user(i, None, None, platform="vk")
    if await admin(i, s):
        return
    if cmd in ("/start", "/menu"):
        ref = ""
        if cmd == "/start" and len(first) > 1:
            ref = first[1]
        return await start_user(i, "", ref)
    if cmd == "/help":
        return await help_text(i)
    if cmd == "/edit":
        return await begin_birth(i)
    if cmd == "/me":
        return await profile(i)
    if cmd == "/invite":
        return await invite(i)
    if cmd == "/top":
        return await show_top(i)
    if cmd == "/signday":
        return await day_message(i)
    if cmd == "/glossary":
        return await tool(i, "glossary")
    if cmd == "/whoami":
        return await send(i, "Твой VK user_id: **" + str(i) + "**", back())
    if cmd in ("/daily_on", "/daily_off"):
        db.set_daily_optin(i, cmd == "/daily_on")
        return await send(i, "🔔 Рассылка " + ("включена" if cmd == "/daily_on" else "выключена") + ".", back())
    if cmd == "/settime":
        try:
            h = int(s.split()[1])
            assert 0 <= h <= 23
        except Exception:
            return await send(i, "Использование: /settime 6 — час по UTC.", back())
        db.set_daily_hour(i, h)
        return await send(i, "🕐 Время рассылки: " + str(h) + ":00 UTC.", back())
    q = states.get(i)
    if q:
        if q["flow"] == "birth":
            return await birth_input(i, s)
        if q["flow"] == "partner":
            return await partner_input(i, s)
        if q["flow"] == "ask":
            return await ask_input(i, s)
        if q["flow"] == "zcompat":
            return await zcompat_input(i, s)
    await show_menu(i)


async def on_callback_event(ev):
    # ev: {"user_id":..., "payload":"{\"command\":...}", "event_id":...}
    i = int(ev.get("user_id") or 0)
    d = parse_payload(ev.get("payload", ""))
    if not i or not d:
        return
    with suppress(Exception):
        await api.answer_callback(ev.get("event_id", ""), i)
    if d.startswith("syn_buy_"):
        return await syn_full(i, int(d[8:]))
    if d.startswith("syn_"):
        return await syn(i, int(d[4:]))
    if d.startswith("main_"):
        return await set_main(i, int(d[5:]))
    if d.startswith("ng_"):
        return await natal_group(i, d[3:])
    if d.startswith("sp_"):
        return await sphere(i, d[3:])
    if d.startswith("compat_with_"):
        return await run_user_compat(i, int(d[12:]))
    if d == "cred_natal":
        return await redeem_credits(i, "natal", "self")
    if d.startswith("cred_syn_"):
        return await redeem_credits(i, "syn", d[9:])
    acts = {
        "menu": lambda: show_menu(i), "edit": lambda: begin_birth(i), "natal": lambda: natal(i),
        "personality": lambda: personality(i), "full": lambda: full(i), "wheel": lambda: wheel(i),
        "pdf": lambda: pdf(i), "profile": lambda: profile(i), "partners": lambda: partners(i),
        "compat_link": lambda: compat_link(i), "add_partner": lambda: add_partner(i),
        "forecasts": lambda: forecasts(i), "day": lambda: forecast(i, "day"),
        "transit": lambda: forecast(i, "transit"), "week": lambda: forecast(i, "week"),
        "solar": lambda: forecast(i, "solar"), "tools": lambda: tools(i), "moon": lambda: tool(i, "moon"),
        "retro": lambda: tool(i, "retro"), "num": lambda: tool(i, "num"),
        "glossary": lambda: tool(i, "glossary"), "dignities": lambda: tool(i, "dignities"),
        "zcompat": lambda: zcompat_begin(i), "ask": lambda: ask_begin(i), "invite": lambda: invite(i),
        "top": lambda: show_top(i), "compat_top": lambda: show_compat_top(i),
        "subscription": lambda: subscription(i), "human": lambda: human_offer(i),
        "daily_toggle": lambda: send(i, "🔔 Послания " + ("включены" if db.toggle_daily(i) else "выключены") + ".", back()),
    }
    if d in acts:
        await acts[d]()


async def on_message_action(act):
    """VK Pay: {'type':'pay_service','transaction_id':...,'user_id':...,'params':{'payload':...}}"""
    if act.get("type") != "pay_service":
        return
    user_id = int(act.get("user_id") or 0)
    tx = act.get("transaction_id")
    params = act.get("params") or {}
    payload_raw = params.get("payload") or act.get("payload") or ""
    if isinstance(payload_raw, dict):
        payload_raw = json.dumps(payload_raw)
    if not user_id or not tx:
        return
    db.upsert_user(user_id, None, None, platform="vk")
    await send(user_id, "💳 Проверяю платёж…")
    await handle_payment_event(user_id, tx, payload_raw)


async def polling():
    while not stop.is_set():
        try:
            ups = await api.updates()
            for upd in ups:
                typ = upd.get("type")
                try:
                    if typ == "message_new":
                        await on_message(upd["object"])
                    elif typ == "message_event":
                        ev = upd["object"]
                        payload = ev.get("payload") or {}
                        if isinstance(payload, str):
                            payload = {"command": payload}
                        await on_callback_event({"user_id": ev.get("user_id"),
                                                 "payload": json.dumps(payload, ensure_ascii=False),
                                                 "event_id": ev.get("event_id")})
                    elif typ == "message_action":
                        await on_message_action(upd["object"])
                except Exception:
                    log.exception("update %s", typ)
        except Exception:
            log.exception("poll")
            await asyncio.sleep(3)


# ---------- фоновые рассылки ----------

REACT_MSGS = {
    1: "🌙 Звёзды соскучились по тебе! Твоё персональное послание дня уже готово.",
    2: "✨ Прошло несколько дней — небо изменилось. Проверь свежий прогноз и транзиты.",
    3: "💫 Мы скучаем! Тебя ждёт новое послание дня, прогноз и совместимость с близкими.",
}


async def weekly_push(free=False):
    iso = dt.date.today().isocalendar()
    week = str(iso.year) + "-W" + str(iso.week)
    users = db.weekly_free_users(week, platform="vk") if free else db.weekly_paid_users(week, platform="vk")
    for i in users:
        try:
            b = db.birth(i)
            c = await asyncio.to_thread(engine.build_chart, b)
            facts = engine.chart_facts(c) + "\n\n" + extras.transit_facts(c)
            if free:
                if not getattr(ai, "cheap_enabled", lambda: False)():
                    continue
                ck = "weekly:free:" + str(i) + ":" + week
                text = db.cache_get(ck) or await ai.weekly_free_digest(facts)
                if text:
                    db.cache_set(ck, text, ai.content_hash("weekly:free", facts))
                if text:
                    await send(i, "🔮 **Твой астро-дайджест недели**\n\n" + text,
                               [[B("🌟 Открыть полную карту", "natal")], [B("💞 Проверить совместимость", "partners")]])
                if text:
                    db.set_week_last(i, week, True)
            else:
                ck = "weekly:paid:" + str(i) + ":" + week
                raw = db.cache_get(ck)
                parts = json.loads(raw) if raw else (await ai.week_reading(facts) if ai.enabled() else None)
                if parts:
                    db.cache_set(ck, json.dumps(parts, ensure_ascii=False), ai.content_hash("weekly:paid:" + week, facts))
                if parts:
                    await send(i, "📅 **Твой персональный прогноз на неделю**")
                    for part in parts:
                        await send(i, part)
                    db.set_week_last(i, week, False)
        except Exception:
            log.exception("weekly push")


async def react_push():
    for stage, days in ((3, 7), (2, 3), (1, 1)):
        for i in db.inactive_users(days, stage, platform="vk"):
            try:
                await send(i, REACT_MSGS[stage], [[B("🔮 Открыть бота", "menu")]])
                db.set_react_stage(i, stage)
            except Exception:
                log.exception("react push")


async def partner_push():
    for i in db.targets("vk"):
        try:
            p = db.get_main_partner(i)
            b = db.birth(i)
            if not p or not b or not ai.enabled():
                continue
            A, Z = await asyncio.gather(asyncio.to_thread(engine.build_chart, b),
                                        asyncio.to_thread(engine.build_chart, db.partner_birth(p)))
            r = engine.synastry(A, Z)
            ck = "partner-day:" + str(i) + ":" + str(p["id"]) + ":" + dt.date.today().isoformat() + \
                 ":" + str(int(db.is_sub(i)))
            text = db.cache_get(ck)
            if not text:
                facts = engine.synastry_aspects_facts(r, "Ты", p["name"])
                text = await ai.cached_generate(ck, facts,
                                                lambda: ai.partner_day(facts, p["name"], db.is_sub(i)),
                                                kind="partner-day:" + str(p["birth_year"]) + str(p["birth_month"]) +
                                                     str(p["birth_day"]) + ":" + str(int(db.is_sub(i))))
            if text:
                await send(i, "💞 **Сегодня для вас с " + p["name"] + "**\n\n" + text)
        except Exception:
            log.exception("partner push")


async def daily_loop():
    marks = {}
    while not stop.is_set():
        now = dt.datetime.now(dt.timezone.utc)
        day = now.date().isoformat()
        hour = now.hour
        for i in db.daily_due(hour, DAILY, day, FREE_SIGNDAY_DAYS, platform="vk"):
            try:
                if await day_message(i, True):
                    db.mark_daily(i, day)
            except Exception:
                log.exception("daily")
        if now.weekday() == 0 and hour >= DAILY and marks.get("week") != day:
            await weekly_push(False)
            await weekly_push(True)
            marks["week"] = day
        if hour >= REACT_HOUR and marks.get("react") != day:
            await react_push()
            marks["react"] = day
        if hour >= PARTNER_HOUR and marks.get("partner") != day:
            await partner_push()
            marks["partner"] = day
        await asyncio.sleep(30)


async def main():
    global api
    if not TOKEN or not GROUP_ID:
        raise SystemExit("Заполните VK_GROUP_TOKEN и VK_GROUP_ID в .env")
    db.set_path(DB)
    db.init()
    api = VkAPI(TOKEN, GROUP_ID)
    name = await api.me()
    log.info("VK bot running for group %s (%s), shared DB: %s", GROUP_ID, name, DB)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    tasks = [asyncio.create_task(polling()), asyncio.create_task(daily_loop())]
    await stop.wait()
    for t in tasks:
        t.cancel()
    await api.close()
    await ai.aclose_client()


if __name__ == "__main__":
    asyncio.run(main())
