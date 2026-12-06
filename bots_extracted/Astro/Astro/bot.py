# -*- coding: utf-8 -*-
"""Астро-бот: натальная карта, синастрия, дневной прогноз. Оплата — Telegram Stars."""
import os
import re
import asyncio
import logging
import datetime
from urllib.parse import quote

from dotenv import load_dotenv

# .env нужно загрузить ДО импорта ai/db — они читают os.getenv при импорте
load_dotenv()

from telegram import (Update, InlineKeyboardButton, InlineKeyboardMarkup,
                      LabeledPrice, BotCommand, InlineQueryResultArticle,
                      InlineQueryResultCachedPhoto, InputTextMessageContent)
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, PreCheckoutQueryHandler,
                          ConversationHandler, ContextTypes, filters,
                          TypeHandler, InlineQueryHandler, ApplicationHandlerStop)
from telegram.error import RetryAfter, Forbidden

import db
import engine
import content
import interpret
import cities
import geo
import ai
import astro
import extras
import media
import texts
import time
import io
import traceback

TOKEN = os.getenv("BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")
DB_PATH = os.getenv("DB_PATH", "astrobot.db")
DAILY_HOUR = int(os.getenv("DAILY_HOUR_UTC", "6") or "6")

PRICE_NATAL = int(os.getenv("PRICE_NATAL", "50"))
PRICE_SYNASTRY = int(os.getenv("PRICE_SYNASTRY", "75"))

# Подписка ASTRO и трата бонусов как доп. способ оплаты разборов
PRICE_SUB = int(os.getenv("PRICE_SUB", "299"))
SUB_DAYS = int(os.getenv("SUB_DAYS", "30"))
CREDITS_NATAL = int(os.getenv("CREDITS_NATAL", "10"))
CREDITS_SYN = int(os.getenv("CREDITS_SYN", "15"))
ASTRO_Q_PER_DAY = int(os.getenv("ASTRO_Q_PER_DAY", "5"))
# Мониторинг основного партнёра — ОТДЕЛЬНЫЙ час дня (не вместе с посланием дня)
PARTNER_HOUR = int(os.getenv("PARTNER_HOUR_UTC", str((DAILY_HOUR + 8) % 24)))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("astrobot")

# Момент старта (аптайм для /health), троттлинг алертов админу, папка бэкапов.
START_TS = time.time()
_LAST_ALERT_TS = 0.0
_ALERT_MIN_INTERVAL = 60.0
BACKUP_DIR = os.getenv("BACKUP_DIR", "backups")
# Ссылки на ConversationHandler'ы — чтобы админ мог сбросить FSM чужого юзера.
_ONBOARD_CONV = None
_PARTNER_CONV = None

# состояния онбординга
B_DATE, B_TIME, B_CITY, B_OFFSET = range(4)
# состояния добавления партнёра
P_NAME, P_DATE, P_TIME, P_CITY, P_OFFSET = range(10, 15)
# режим «спросить астролога»: бесплатных разборов сферы в день
ASK_FREE_PER_DAY = int(os.getenv("ASK_FREE_PER_DAY", "1") or "1")

# типы отношений для нескольких профилей («люди проверяют близких»)
RELATIONS = [
    ("love", "❤️ Отношения / краш"),
    ("marriage", "💍 Партнёр / брак"),
    ("family", "👨‍👩‍👧 Семья"),
    ("friend", "🤝 Друг"),
    ("work", "💼 Коллега"),
]
REL_LABEL = {k: v for k, v in RELATIONS}

# пакеты пополнения баланса звёздами (1⭐ = 1₽) — список через запятую в .env
def _topup_packs_from_env():
    raw = os.getenv("TOPUP_PACKS", "") or ""
    packs = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            n = int(part)
        except ValueError:
            continue
        if n > 0:
            packs.append(n)
    return packs or [50, 100, 250, 500, 1000]


TOPUP_PACKS = _topup_packs_from_env()

# реактивационные пуши неактивным (час UTC рассылки)
REACT_HOUR = int(os.getenv("REACT_HOUR_UTC", "15") or "15")

# Контакт живого астролога (кнопка «Написать астрологу») — настраивается в .env
ASTROLOGER_URL = os.getenv("ASTROLOGER_URL", "").strip() or "https://t.me/releader"
# Цена ручного разбора у живого астролога (только текст в оффере, оплата вне бота)
ASTROLOGER_PRICE = os.getenv("ASTROLOGER_PRICE", "1999₽").strip()


# === АУДИТ-ФИКС: общая инфраструктура ===
_BUSY = set()  # uid с активным тяжёлым расчётом (анти-кликерство в пределах процесса)

_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F0FF"
    "\U0001F900-\U0001F9FF\U00002190-\U000021FF\U00002300-\U000023FF]",
    flags=re.UNICODE)


def _clean_name(name, limit=24):
    """Убирает emoji (нет глифа в DejaVuSans → □ на карточке) и режет длинное имя."""
    s = _EMOJI_RE.sub("", name or "").strip()
    return (s[:limit - 1] + "\u2026") if len(s) > limit else s


def single_flight(fn):
    """Не запускать второй тяжёлый расчёт для того же юзера, пока идёт первый.

    Замок хранится в БД (db.acquire_busy / db.release_busy), поэтому переживает
    запуск бота в НЕСКОЛЬКО воркеров/реплик — в отличие от set() в памяти одного
    процесса. Память процесса (_BUSY) остаётся быстрым локальным дублёром на
    случай, если БД-замок почему-то недоступен.
    """
    async def _wrapper(update, ctx):
        uid = update.effective_user.id if update.effective_user else 0
        use_db = True
        try:
            got = db.acquire_busy(uid)
        except Exception:
            use_db = False
            got = uid not in _BUSY
        if not got:
            q = update.callback_query
            if q:
                try:
                    await q.answer("\u23f3 Уже считаю твой разбор, секунду…")
                except Exception:
                    pass
            return
        _BUSY.add(uid)
        try:
            return await fn(update, ctx)
        finally:
            _BUSY.discard(uid)
            if use_db:
                try:
                    db.release_busy(uid)
                except Exception:
                    pass
    return _wrapper


async def build_chart_async(birth):
    """Тяжёлая астро-математика — в пул потоков, чтобы не блокировать event loop."""
    return await asyncio.to_thread(engine.build_chart, birth)


async def synastry_async(a, b):
    return await asyncio.to_thread(engine.synastry, a, b)


def is_admin(uid):
    """Админ определяется по ADMIN_ID из .env."""
    return bool(ADMIN_ID) and uid == ADMIN_ID


def has_full(uid):
    """Полный доступ: админ или купленный разбор натальной карты (мастер-ключ)."""
    return is_admin(uid) or db.has_unlock(uid, "natal", "self")


def _owned_partner(uid, pid):
    """АУДИТ-ФИКС 1.6 (IDOR): возвращает партнёра ТОЛЬКО если он
    принадлежит этому пользователю, иначе None (защита от подбора pid)."""
    try:
        p = db.get_partner(int(pid))
    except Exception:
        return None
    if not p or int(p.get("owner_id") or 0) != int(uid):
        return None
    return p


def _need_birth_kb():
    """АУДИТ-ФИКС UX 2.1: кнопка вместо тупика «Сначала /start»."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("📝 Заполнить данные", callback_data="editbirth")]])


def has_sub(uid):
    """Активная подписка ASTRO (админу открыто всё)."""
    return is_admin(uid) or db.is_sub(uid)


def _uname_of(uid):
    """Подпись на карточке: сначала имя пользователя; если имени нет — ник (username без @)."""
    try:
        u = db.get_user(uid) or {}
        nm = (u.get("name") or "").strip()
        if nm:
            return _clean_name(nm)
        return _clean_name((u.get("username") or "").strip())
    except Exception:
        return ""


def bot_link(payload=""):
    base = "https://" + "t.me/" + (BOT_USERNAME or "your_bot")
    if payload:
        return base + "?start=" + payload
    return base


def share_link(text, payload=""):
    url = quote(bot_link(payload))
    return "https://" + "t.me/share/url?url=" + url + "&text=" + quote(text)


def main_menu():
    kb = [
        [InlineKeyboardButton("🌟 Натальная карта", callback_data="natal"),
         InlineKeyboardButton("🪞 Карта личности", callback_data="personality_card")],
        [InlineKeyboardButton("💞 Совместимость", callback_data="syn_menu"),
         InlineKeyboardButton("✨ Послание дня", callback_data="signday")],
        [InlineKeyboardButton("🔮 Прогнозы", callback_data="forecasts"),
         InlineKeyboardButton("🧩 Астро-инструменты", callback_data="tools")],
        [InlineKeyboardButton("⭐ Подписка ASTRO", callback_data="astro")],
        [InlineKeyboardButton("🎁 Пригласить друзей", callback_data="invite"),
         InlineKeyboardButton("👤 Профиль", callback_data="profile")],
    ]
    return InlineKeyboardMarkup(kb)


def parse_date(text):
    m = re.match(r"^\s*(\d{1,2})[.\-/ ](\d{1,2})[.\-/ ](\d{4})\s*$", text)
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1900 <= y <= 2030):
        return None
    try:
        _bd = datetime.date(y, mo, d)  # реальная проверка: отсекает 31.02, 30.02, 29.02 невисокосного
    except ValueError:
        return None
    if _bd > datetime.date.today():  # дата рождения не может быть в будущем
        return None
    return y, mo, d


def parse_time(text):
    t = text.strip().lower()
    if t in ("не знаю", "-", "пропустить", "skip"):
        return 12.0, False
    m = re.match(r"^\s*(\d{1,2})[:. ](\d{2})\s*$", text)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return h + mi / 60.0, True


async def _offer_pending_compat(msg, ctx, uid):
    """Если пришёл по ссылке совместимости — предлагаем расчёт."""
    other = ctx.user_data.pop("compat_with", None)
    if not other:
        return
    if not db.user_birth(other):
        return
    ou = db.get_user(other)
    oname = (ou.get("name") if ou else None) or "другом"
    kb = [[InlineKeyboardButton("💞 Узнать совместимость с " + oname,
                                callback_data="runcompat_" + str(other))]]
    await msg.reply_text(
        "💞 Тебя позвали проверить астро-совместимость! Жми 👇",
        reply_markup=InlineKeyboardMarkup(kb))


# АУДИТ-ФИКС 3.3: лестница наград за стрики (retention-ядро).
# Настраивается в .env: STREAK_REWARDS="рубеж:тип:сколько" через запятую,
# где тип = credits (бонусы 🎟️) или sub (дни подписки ASTRO).
_STREAK_REWARDS_DEFAULT = [(3, "credits", 1), (7, "credits", 2), (30, "sub", 7)]


def _streak_rewards_from_env():
    raw = os.getenv("STREAK_REWARDS", "") or ""
    out = []
    for part in raw.replace(";", ",").split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) != 3:
            continue
        try:
            milestone, amount = int(bits[0]), int(bits[2])
        except ValueError:
            continue
        kind = bits[1].lower()
        if milestone > 0 and amount > 0 and kind in ("credits", "sub"):
            out.append((milestone, kind, amount))
    if not out:
        out = list(_STREAK_REWARDS_DEFAULT)
    out.sort(key=lambda x: x[0])
    return out


STREAK_REWARDS = _streak_rewards_from_env()
STREAK_GIFTS = tuple(m for m, _kind, _amount in STREAK_REWARDS)


def _streak_next_gift(count):
    """Ближайшая невзятая награда-рубеж (или None)."""
    for t in STREAK_GIFTS:
        if count < t:
            return t
    return None


def _streak_progress_line(count):
    """Прогресс-бар «🔥 5/7 до подарка» — показываем в каждом пуше."""
    nxt = _streak_next_gift(count)
    if not nxt:
        return ""
    filled = max(0, min(count, nxt))
    bar = "■" * filled + "□" * (nxt - filled)
    return "🔥 " + bar + "  " + str(count) + "/" + str(nxt) + " до подарка"


def _grant_streak_reward(uid, milestone):
    """Выдаёт награду за рубеж стрика. Возвращает текст-подарок."""
    try:
        for m, kind, amount in STREAK_REWARDS:
            if m != milestone:
                continue
            if kind == "sub":
                db.grant_sub(uid, amount)
                return ("🎁 " + str(m) + " дней подряд — дарю " + str(amount) +
                        " дн. подписки ASTRO ⭐!")
            db.add_referral_credit(uid, amount)
            return ("🎁 " + str(m) + " дней подряд — держи +" + str(amount) +
                    " бонус 🎟️!")
        db.add_referral_credit(uid, 1)
        return ("🎁 " + str(milestone) + " дней подряд — держи +1 бонус 🎟️!")
    except Exception as e:
        log.warning("streak reward failed for %s: %s", uid, e)
        return ""


async def _send_streak(msg, uid):
    """Засчитывает стрик за заход в дневной прогноз."""
    today = datetime.date.today().isoformat()
    st = db.touch_streak(uid, today)
    if not st["advanced"]:
        return
    line = "🔥 Стрик: " + str(st["count"]) + " дней подряд!"
    if st["count"] >= 2 and st["count"] == st["best"]:
        line += " Личный рекорд 🏆"
    if st["milestone"]:
        gift = _grant_streak_reward(uid, st["milestone"])
        if gift:
            line += "\n" + gift
    prog = _streak_progress_line(st["count"])
    if prog:
        line += "\n" + prog
    await msg.reply_text(line)


# ---------- /start и онбординг ----------
async def _send_card(msg, png, caption="", kb=None, ctx=None, share_text=""):
    if not png:
        return
    try:
        bio = io.BytesIO(png)
        bio.name = "card.png"
        sent = await msg.reply_photo(bio, caption=caption, reply_markup=kb)
        # Запоминаем file_id последней карточки — чтобы кнопка «Поделиться
        # карточкой» могла переслать саму картинку через inline-режим.
        if sent is not None and getattr(sent, "photo", None):
            _fid = sent.photo[-1].file_id
            _txt = share_text or caption or "Мой астро-разбор 🔮"
            if ctx is not None:
                try:
                    ctx.user_data["share_card"] = {"file_id": _fid, "text": _txt}
                except Exception:
                    pass
            # Дублируем в БД, чтобы inline-шеринг работал даже после рестарта.
            try:
                db.set_last_card(msg.chat.id, _fid, _txt)
            except Exception:
                pass
    except Exception:
        pass


def _share_card_kb(text, payload=""):
    """Кнопка «Поделиться карточкой» — отправляет САМУ картинку через inline-режим."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("📤 Поделиться карточкой",
                               switch_inline_query="")]])


async def inline_share(update, ctx):
    """Inline-режим: отдаём последнюю карточку пользователя как фото.
    Требует включённого inline-режима у бота (@BotFather → /setinline)."""
    iq = update.inline_query
    if iq is None:
        return
    results = []
    # Сначала берём карточку из БД (переживает рестарт), потом — fallback на память.
    card = None
    _iquid = iq.from_user.id if iq.from_user else None
    if _iquid:
        try:
            card = db.get_last_card(_iquid)
        except Exception:
            card = None
    if not card:
        card = ctx.user_data.get("share_card") if ctx.user_data else None
    # compat_-ссылка по умолчанию: двусторонняя совместимость + засчёт реферала.
    _share_link = bot_link(("compat_" + str(_iquid)) if _iquid else "")
    if card and card.get("file_id"):
        cap = ((card.get("text") or "Мой астро-разбор 🔮") + "\n\n" + _share_link)
        results.append(InlineQueryResultCachedPhoto(
            id="card",
            photo_file_id=card["file_id"],
            caption=cap[:1024]))
    else:
        results.append(InlineQueryResultArticle(
            id="link",
            title="Сначала создай карточку в боте",
            description="Открой бота, сделай разбор — и сможешь поделиться карточкой.",
            input_message_content=InputTextMessageContent(
                "🔮 Мой астро-бот — попробуй и ты: " + _share_link)))
    try:
        await iq.answer(results, cache_time=1, is_personal=True)
    except Exception:
        pass


class _Spinner:
    def __init__(self, msg, base):
        self.msg = msg
        self.base = base
        self.task = None

    async def _run(self):
        frames = ["🔮", "✨", "🌙", "⭐", "🪩"]
        i = 0
        try:
            while True:
                try:
                    await self.msg.edit_text(frames[i % len(frames)] + " " + self.base + "…")
                    await self.msg.chat.send_action(ChatAction.TYPING)
                except Exception:
                    pass
                await asyncio.sleep(1.2)
                i += 1
        except asyncio.CancelledError:
            return

    def start(self):
        try:
            self.task = asyncio.create_task(self._run())
        except Exception:
            self.task = None

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except Exception:
                pass


async def _spin(msg, base="Считаю карту"):
    try:
        await msg.chat.send_action(ChatAction.TYPING)
        ph = await msg.reply_text("🔮 " + base + "…")
    except Exception:
        return None, None
    sp = _Spinner(ph, base)
    sp.start()
    return ph, sp


async def _done(ph, sp):
    if sp is not None:
        try:
            await sp.stop()
        except Exception:
            pass
    if ph is not None:
        try:
            await ph.delete()
        except Exception:
            pass


def _msg_chunks(text, limit=3900):
    """Бьёт длинный текст на сообщения Telegram по абзацам (лимит ~4096)."""
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    out = []
    cur = ""
    for para in text.split("\n\n"):
        if cur and len(cur) + len(para) + 2 > limit:
            out.append(cur.rstrip())
            cur = ""
        cur += para + "\n\n"
    if cur.strip():
        out.append(cur.rstrip())
    return out or [text[:limit]]


def _headline(s, n=110):
    for ln in (s or "").split("\n"):
        ln = ln.strip()
        if len(ln) > 10:
            return ln[:n] + ("…" if len(ln) > n else "")
    return (s or "").strip()[:n]


def _compat_tagline(score):
    if score >= 85:
        return "Космос свёл вас не случайно ✨"
    if score >= 70:
        return "Сильная связь и притяжение 💫"
    if score >= 55:
        return "Хороший потенциал — есть над чем расти"
    if score >= 40:
        return "Непросто, но точно небанально"
    return "Вызов для обоих — но всё в ваших руках"


async def edit_birth_start(update, ctx):
    ctx.user_data["awaiting_q"] = False
    q = update.callback_query
    if q:
        await q.answer()
        msg = q.message
    else:
        msg = update.message
    await msg.reply_text(
        "✏️ Меняем твои данные рождения. Напиши дату рождения "
        "ДД.ММ.ГГГГ, например 12.07.1995")
    return B_DATE


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    # Снимаем флаг ожидания вопроса: если юзер нажал «Спросить», не дописал и
    # ушёл в /start, его ввод в онбординге не должен попасть в обработчик вопроса.
    ctx.user_data["awaiting_q"] = False
    ref = None
    compat_with = None
    if ctx.args:
        arg = ctx.args[0]
        m = re.match(r"ref_(\d+)", arg)
        if m:
            ref = int(m.group(1))
        m2 = re.match(r"compat_(\d+)", arg)
        if m2:
            compat_with = int(m2.group(1))
            if ref is None:
                ref = compat_with
        # АУДИТ-ФИКС 3.4 (UTM): запоминаем источник трафика (?start=src_...).
        ms = re.match(r"src_([A-Za-z0-9_\-]{1,40})", arg)
        if ms:
            ctx.user_data["_src"] = ms.group(1)
        if ref == u.id:
            ref = None
        if compat_with == u.id:
            compat_with = None
    res = db.upsert_user(u.id, u.username, u.full_name, referred_by=ref)
    # АУДИТ-ФИКС 3.4: фиксируем источник ТОЛЬКО при первом визите.
    if res.get("created"):
        _src = ctx.user_data.pop("_src", None)
        if _src:
            try:
                db.set_source(u.id, _src)
            except Exception:
                pass
        elif ref:
            try:
                db.set_source(u.id, "ref")
            except Exception:
                pass
    if res.get("created") and res.get("referred_by"):
        rby = res["referred_by"]
        # АУДИТ-ФИКС: реально начисляем обещанный бонус-билет пригласившему
        try:
            db.add_referral_credit(rby, 1)
        except Exception:
            pass
        try:
            n_ref = db.count_referrals(rby)
            extra = ""
            if n_ref == 1:
                extra = ("\n\n✨ Поздравляю — теперь тебе будет приходить "
                         "персональное «Послание дня» автоматически каждое "
                         "утро, без единой кнопки!")
            await ctx.bot.send_message(
                rby,
                "🎉 По твоей ссылке пришёл новый друг! Спасибо 🙏" + extra)
        except Exception:
            pass
    if compat_with:
        ctx.user_data["compat_with"] = compat_with
    existing = db.user_birth(u.id)
    if existing:
        await update.message.reply_text(menu_caption(u.id), reply_markup=main_menu())
        await _offer_pending_compat(update.message, ctx, u.id)
        return ConversationHandler.END
    await update.message.reply_text(texts.WELCOME)
    return B_DATE


async def b_date(update, ctx):
    r = parse_date(update.message.text)
    if not r:
        await update.message.reply_text(
            "📅 Не понял дату. Напиши в формате ДД.ММ.ГГГГ, например: 12.07.1995")
        return B_DATE
    ctx.user_data["by"], ctx.user_data["bm"], ctx.user_data["bd"] = r
    await update.message.reply_text(
        "🕐 Шаг 2 из 3 — во сколько родился? Формат ЧЧ:ММ (напр. 14:30).\n"
        "Если не знаешь — напиши «не знаю» (без точного времени не строю "
        "Асцендент и дома — остальное посчитаю).")
    return B_TIME


async def b_time(update, ctx):
    r = parse_time(update.message.text)
    if r is None:
        await update.message.reply_text(
            "🕐 Формат ЧЧ:ММ, напр. 09:15. Или напиши «не знаю».")
        return B_TIME
    ctx.user_data["bh"] = r[0]
    ctx.user_data["time_known"] = r[1]
    await update.message.reply_text(
        "🏙 Шаг 3 из 3 — в каком городе родился? Напиши название (напр. Москва).")
    return B_CITY


async def _finish_onboarding(msg, ctx, uid, note=""):
    """Завершает онбординг: подтверждает сохранение и открывает меню."""
    try:
        await msg.reply_text(
            "✅ Готово! Данные рождения сохранены" + (note or "") + ".\n\n" +
            menu_caption(uid), reply_markup=main_menu())
    except Exception as e:
        log.warning("finish onboarding caption failed: %s", e)
        await msg.reply_text(
            "✅ Готово! Данные рождения сохранены. Открой меню ниже 👇",
            reply_markup=main_menu())
    try:
        await _offer_pending_compat(msg, ctx, uid)
    except Exception as e:
        log.warning("offer pending compat failed: %s", e)


async def b_city(update, ctx):
    city = (update.message.text or "").strip()
    if not city:
        await update.message.reply_text(
            "\U0001f3d9 Напиши название города текстом, например: Москва")
        return B_CITY
    found = cities.lookup(city)
    if found:
        lat, lon, tz = found
        by, bm, bd = ctx.user_data["by"], ctx.user_data["bm"], ctx.user_data["bd"]
        bh = ctx.user_data["bh"]
        off = geo.offset_hours(tz, by, bm, bd, bh)
        if off is None:
            off = 0.0
        db.set_birth(update.effective_user.id, by, bm, bd, bh, off,
                     lat, lon, city, tz,
                     time_known=ctx.user_data.get("time_known", True))
        await _finish_onboarding(update.message, ctx,
                                 update.effective_user.id)
        return ConversationHandler.END
    # онлайн-поиск любого города мира
    g = None
    try:
        g = await geo.geocode(city)
    except Exception as e:
        log.warning("geocode failed: %s", e)
    if g:
        by, bm, bd = ctx.user_data["by"], ctx.user_data["bm"], ctx.user_data["bd"]
        bh = ctx.user_data["bh"]
        off = geo.offset_hours(g["tz"], by, bm, bd, bh)
        if off is None:
            off = 0.0
        label = g.get("label", city)
        db.set_birth(update.effective_user.id, by, bm, bd, bh, off,
                     g["lat"], g["lon"], label, g["tz"],
                     time_known=ctx.user_data.get("time_known", True))
        await _finish_onboarding(update.message, ctx,
                                 update.effective_user.id,
                                 note=" (" + label + ")")
        return ConversationHandler.END
    ctx.user_data["city"] = city
    # АУДИТ-ФИКС UX 2.6: кнопки-пресеты вместо «введи число».
    _tzkb = InlineKeyboardMarkup([
        [InlineKeyboardButton("МСК +3", callback_data="tzpreset_3"),
         InlineKeyboardButton("ЕКБ +5", callback_data="tzpreset_5"),
         InlineKeyboardButton("НСК +7", callback_data="tzpreset_7")]])
    await update.message.reply_text(
        "Не нашёл такой город. Выбери часовой пояс кнопкой 👇\n"
        "или напиши смещение от UTC числом (напр. 3).",
        reply_markup=_tzkb)
    return B_OFFSET


async def b_offset(update, ctx):
    try:
        off = float(update.message.text.strip().replace(",", "."))
    except ValueError:
        await update.message.reply_text("Нужно число, напр. 3")
        return B_OFFSET
    if not (-12 <= off <= 14):
        await update.message.reply_text(
            "Часовой пояс должен быть от -12 до +14. Напр. 3")
        return B_OFFSET
    db.set_birth(update.effective_user.id, ctx.user_data["by"],
                 ctx.user_data["bm"], ctx.user_data["bd"],
                 ctx.user_data["bh"], off, None, None,
                 ctx.user_data.get("city"),
                 time_known=ctx.user_data.get("time_known", True))
    await _finish_onboarding(update.message, ctx, update.effective_user.id,
                             note=" (без Асцендента — нет координат города)")
    return ConversationHandler.END


async def b_offset_preset(update, ctx):
    """АУДИТ-ФИКС UX 2.6: выбор часового пояса кнопкой-пресетом."""
    q = update.callback_query
    await q.answer()
    try:
        off = float(q.data.split("_")[1])
    except (ValueError, IndexError):
        off = 0.0
    uid = q.from_user.id
    db.set_birth(uid, ctx.user_data["by"], ctx.user_data["bm"],
                 ctx.user_data["bd"], ctx.user_data["bh"], off, None, None,
                 ctx.user_data.get("city"),
                 time_known=ctx.user_data.get("time_known", True))
    await _finish_onboarding(q.message, ctx, uid,
                             note=" (без Асцендента — нет координат города)")
    return ConversationHandler.END


async def cancel(update, ctx):
    await update.message.reply_text(
        "Ок, отменил 👌 Открой меню — /menu", reply_markup=main_menu())
    return ConversationHandler.END


async def cancel_menu(update, ctx):
    """Любая команда посреди диалога: выходим из него и показываем меню,
    чтобы бот не «залипал» в состоянии заполнения данных."""
    for k in ("by", "bm", "bd", "bh", "city", "time_known",
              "p_name", "p_city", "p_kind",
              "p_by", "p_bm", "p_bd", "p_bh", "p_rel"):
        ctx.user_data.pop(k, None)
    await cmd_menu(update, ctx)
    return ConversationHandler.END


# АУДИТ-ФИКС: любой не-текст (стикер/гео/голос/фото) внутри FSM
_NON_TEXT = ~filters.TEXT & ~filters.COMMAND & ~filters.SUCCESSFUL_PAYMENT


async def _reprompt_non_text(update, ctx):
    """Стикер/гео/голос/фото вместо текста — вежливо переспрашиваем, не выходя из состояния."""
    try:
        await update.message.reply_text(
            "Мне нужен ответ ТЕКСТОМ \U0001f642 Например: дата ДД.ММ.ГГГГ или время ЧЧ:ММ.\n"
            "Хочешь выйти — нажми /menu")
    except Exception:
        pass
    return None  # остаёмся в текущем состоянии


async def on_free_text(update, ctx):
    """Любой текст вне сценариев: личный вопрос (подписка ASTRO) или меню."""
    uid = update.effective_user.id
    if ctx.user_data.get("awaiting_q"):
        ctx.user_data["awaiting_q"] = False
        question = (update.message.text or "").strip()
        # снимок статуса подписки фиксируем в начале запроса (момент проверки),
        # чтобы истечение между гейтом и тяжёлым AI-вызовом не меняло исход.
        sub_ok = is_admin(uid) or has_sub(uid)
        if not sub_ok:
            await update.message.reply_text(
                "Личные вопросы доступны в подписке ⭐ ASTRO.",
                reply_markup=main_menu())
            return
        day = datetime.date.today().isoformat()
        # атомарно резервируем попытку (проверка-инкремент одним UPDATE) —
        # закрывает гонку при спаме быстрыми сообщениями.
        reserved = is_admin(uid) or db.try_use_feature_today(
            uid, "astro_q", day, ASTRO_Q_PER_DAY)
        if not reserved:
            await update.message.reply_text(
                "На сегодня вопросы закончились — возвращайся завтра 🌙",
                reply_markup=main_menu())
            return
        birth = db.user_birth(uid)
        if not birth:
            if not is_admin(uid):
                db.release_feature_today(uid, "astro_q", day)
            await update.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
            return
        chart = await build_chart_async(birth)
        facts = engine.chart_facts(chart) + "\n\n" + extras.transit_facts(chart)
        _ph, _sp = await _spin(update.message, "Смотрю твою карту")
        try:
            ans = await ai.ask_answer(question, facts)
        except Exception:
            ans = None
        await _done(_ph, _sp)
        if not ans:
            # AI не ответил — освобождаем зарезервированную попытку (не списываем)
            if not is_admin(uid):
                db.release_feature_today(uid, "astro_q", day)
            await update.message.reply_text(
                "⚠️ Звёзды сейчас перегружены — задай вопрос ещё раз через пару "
                "минут (попытка не списана) 🙏",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔁 Повторить", callback_data="ask")],
                    [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))
            return
        if not is_admin(uid):
            left = ASTRO_Q_PER_DAY - db.feature_count_today(uid, "astro_q", day)
        else:
            left = ASTRO_Q_PER_DAY
        kb = [[InlineKeyboardButton("💬 Ещё вопрос", callback_data="ask")],
              [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
        for ch in _msg_chunks(ans):
            await update.message.reply_text(ch)
            await asyncio.sleep(0.2)
        await update.message.reply_text(
            "Осталось сегодня: " + str(max(0, left)) + " из " + str(ASTRO_Q_PER_DAY),
            reply_markup=InlineKeyboardMarkup(kb))
        return
    await update.message.reply_text(
        "Я общаюсь через кнопки 🙂 Открой меню и выбери, что нужно:",
        reply_markup=main_menu())


# ---------- кэш разборов натала (PDF и повторные клики не жгут токены) ----------
def _natal_sig(birth):
    """Стабильная подпись карты: при смене данных рождения кэш не пересекается."""
    try:
        return "{}-{}-{}_{}_{}_{}".format(
            birth.get("year"), birth.get("month"), birth.get("day"),
            birth.get("hour"), birth.get("lat"), birth.get("lon"))
    except Exception:
        return "x"


def _ncache_key(uid, part, birth=None):
    """Ключ кэша разобранного раздела натала в таблице ai_cache."""
    sig = _natal_sig(birth) if birth else "_"
    return "natal:{}:{}:{}".format(uid, sig, part)


# ---------- натальная карта ----------
async def _send_natal_visuals(q, ctx, chart, uname, uid):
    """Бесплатные визуалы натальной карты — отправляются ВСЕМ картинками,
    без текстового дампа:
      1) полная карта-схема (все планеты по знакам и домам)
      2) карточка аспектов
      3) карта-колесо
    Живой ИИ-разбор остаётся платным и идёт отдельно."""
    if not media.available():
        return
    _un = _uname_of(uid)
    # 1) Полная карта-схема
    try:
        _pcard = await asyncio.to_thread(
            media.natal_positions_card_png, chart, uname, _un)
        if _pcard:
            await _send_card(
                q.message, _pcard,
                "🌌 Твоя натальная карта — все планеты по знакам и домам",
                kb=_share_card_kb("Моя натальная карта 🌌 Узнай свою!"),
                ctx=ctx, share_text="Моя натальная карта 🌌")
    except Exception:
        pass
    # 2) Карточка аспектов
    try:
        _asps = engine.all_aspects(chart)
        _acard = await asyncio.to_thread(
            media.natal_aspects_card_png, _asps, uname, _un)
        if _acard:
            await _send_card(
                q.message, _acard,
                "🔗 Ключевые аспекты твоей карты",
                kb=_share_card_kb("Аспекты моей натальной карты 🔗"),
                ctx=ctx, share_text="Аспекты моей карты 🔗")
    except Exception:
        pass
    # 3) Карта-колесо
    try:
        _wheel = await asyncio.to_thread(media.chart_wheel_png, chart)
        if _wheel:
            await _send_card(
                q.message, _wheel,
                "🌌 Карта-колесо — планеты, дома и аспекты",
                kb=_share_card_kb("Моя карта-колесо 🌌"),
                ctx=ctx, share_text="Моя карта-колесо 🌌")
    except Exception:
        pass


@single_flight
async def show_natal(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    chart = await build_chart_async(birth)
    uname = (db.get_user(uid) or {}).get("name") or ""
    full = has_full(uid) or db.has_unlock(uid, "natal", "self")
    if not full:
        # БЕСПЛАТНО: полная карта-схема + аспекты + колесо (картинками, без текста)
        await _send_natal_visuals(q, ctx, chart, uname, uid)
        # Платный продукт — только живой ИИ-разбор. Без текстового дампа позиций.
        text = ""
        if ai.enabled():
            try:
                _tz = await ai.natal_teaser(engine.chart_facts(chart))
            except Exception:
                _tz = ""
            if _tz:
                text += "✨ " + _tz
        text += texts.NATAL_PAYWALL.format(price=PRICE_NATAL)
        text = text.strip()
        db.log_event(uid, "natal", "view_paywall")
        kb = [[InlineKeyboardButton(f"Открыть полную карту ({PRICE_NATAL}⭐)",
                                    callback_data="buy_natal")]]
        if db.get_balance(uid) >= PRICE_NATAL:
            kb.append([InlineKeyboardButton(
                f"💎 Оплатить с баланса ({PRICE_NATAL}₽)",
                callback_data="paybal_natal")])
        if db.get_referral_credits(uid) >= CREDITS_NATAL:
            kb.append([InlineKeyboardButton(
                f"🎟️ Открыть за {CREDITS_NATAL} бонусов",
                callback_data="crednatal")])
        kb.append([InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")])
        await q.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb))
        return
    # Полный разбор: сначала визуалы (карта-схема + аспекты + колесо),
    # затем — живая расшифровка от ИИ.
    await _send_natal_visuals(q, ctx, chart, uname, uid)
    if ai.enabled():
        facts = engine.chart_facts(chart)
        _status = await q.message.reply_text(
            "🔮 Анализирую твою карту целиком — Солнце, Луна, дома, аспекты…\n"
            "Через минуту пришлю общий портрет, а детали — по кнопкам.")
        try:
            await q.message.chat.send_action(ChatAction.TYPING)
        except Exception:
            pass
        _ov_key = _ncache_key(uid, "overview", birth)
        overview = db.cache_get(_ov_key)
        if not overview:
            try:
                overview = await ai.natal_overview(facts)
            except Exception:
                overview = None
            if overview:
                db.cache_set(_ov_key, overview)
        if overview:
            db.claim_delivery(uid, "natal", "self")
            try:
                await _status.delete()
            except Exception:
                pass
            await q.message.reply_text("🌟 Общее — главное по всей твоей карте 👇")
            for chunk in _msg_chunks(overview):
                await q.message.reply_text(chunk)
                await asyncio.sleep(0.3)
            await q.message.reply_text(content.DISCLAIMER)
            # карточка-портрет (колесо и PDF — по кнопкам ниже)
            phrase = await ai.personality_phrase(facts)
            if media.available():
                try:
                    await q.message.chat.send_action(ChatAction.UPLOAD_PHOTO)
                    _ncard = await asyncio.to_thread(media.natal_card_png, 
                        uname, chart["sun"]["sign"], chart["moon"]["sign"],
                        (chart.get("asc") or {}).get("sign", ""), phrase or "",
                        username=_uname_of(uid))
                    await _send_card(q.message, _ncard,
                                     "✨ " + (phrase or "Твой астропортрет"),
                                     kb=_share_card_kb("Мой астропортрет ✨ А какой у тебя?"),
                                     ctx=ctx, share_text="Мой астропортрет ✨ А какой у тебя?")
                except Exception:
                    pass
            await _natal_sections_kb(q.message)
            return
        _rn = ""
        if (not is_admin(uid)) and db.has_unlock(uid, "natal", "self"):
            if db.refund_unlock_or_skip(uid, "natal", "self", PRICE_NATAL,
                                        "fail:natal:self",
                                        "Возврат: разбор не собрался"):
                _rn = ("\n\n💎 Мы вернули " + str(PRICE_NATAL) + "₽ на твой баланс — "
                       "попробуй открыть карту чуть позже, это уже бесплатно.")
        try:
            await _status.edit_text(
                "⚠️ Звёзды сейчас перегружены, разбор пока не собрался — "
                "попробуй ещё раз через пару минут 🙏" + _rn)
        except Exception:
            await q.message.reply_text(
                "⚠️ Звёзды сейчас перегружены — попробуй ещё раз через пару минут 🙏"
                + _rn)
        await _natal_extras(q)
        return
    await q.message.reply_text(
        "⚠️ Персональные разборы временно недоступны. Попробуй позже 🙏",
        reply_markup=main_menu())


# ---------- синастрия ----------
async def syn_menu(update, ctx):
    q = update.callback_query
    await q.answer()
    partners = db.list_partners(q.from_user.id)
    kb = [[InlineKeyboardButton("➕ Добавить человека", callback_data="add_partner")],
          [InlineKeyboardButton("🔗 Сравнить с другом по ссылке",
                                callback_data="compat_link")],
          [InlineKeyboardButton("🏆 Топ совместимостей", callback_data="compat_top")]]
    for p in partners[:12]:
        rel = p.get("relation") or ""
        emoji = REL_LABEL.get(rel, "💞").split(" ")[0] if rel else "💞"
        kb.append([InlineKeyboardButton(
            emoji + " " + _clean_name(p["name"], 22), callback_data="syn_" + str(p["id"]))])
    kb.append([InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")])
    if not partners:
        txt = ("💞 Тут будут «Мои люди» — все, с кем ты сверяешь совместимость.\n\n"
               "Пока пусто 🤍 Добавь первого человека (партнёра, друга, маму, коллегу) "
               "и узнай вашу совместимость в цифрах + детальный разбор пары. "
               "А одного можно сделать основным — и получать ежедневный прогноз "
               "по вашим отношениям.\n\n👇 Начни с «Добавить человека»")
    else:
        txt = ("💞 Совместимость — сравнение двух карт.\n\n"
               "Добавь любого человека и укажи тип отношений (брак, отношения, "
               "семья, друг, коллега) — можно хранить и проверять сколько угодно близких.")
    await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb))


async def add_partner_menu(update, ctx):
    """Выбор типа отношений перед добавлением человека."""
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton(lbl, callback_data="addp_" + key)]
          for key, lbl in RELATIONS]
    kb.append([InlineKeyboardButton("⬅️ Назад", callback_data="syn_menu")])
    await q.message.reply_text(
        "Кого добавляем? Выбери тип отношений — так разбор будет точнее 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def add_partner_start(update, ctx):
    q = update.callback_query
    await q.answer()
    ctx.user_data["awaiting_q"] = False
    rel = "love"
    if q.data and q.data.startswith("addp_"):
        rel = q.data.split("_", 1)[1]
    ctx.user_data["p_rel"] = rel
    await q.message.reply_text(
        REL_LABEL.get(rel, "") + "\nКак зовут человека? (имя для отображения)")
    return P_NAME


async def p_name(update, ctx):
    ctx.user_data["p_name"] = update.message.text.strip()[:40]
    await update.message.reply_text("📅 Дата рождения человека — ДД.ММ.ГГГГ (напр. 03.02.1998)")
    return P_DATE


async def p_date(update, ctx):
    r = parse_date(update.message.text)
    if not r:
        await update.message.reply_text("📅 Не понял дату. Пример: 03.02.1998")
        return P_DATE
    ctx.user_data["p_by"], ctx.user_data["p_bm"], ctx.user_data["p_bd"] = r
    await update.message.reply_text("🕐 Время рождения ЧЧ:ММ или напиши «не знаю»")
    return P_TIME


async def p_time(update, ctx):
    r = parse_time(update.message.text)
    if r is None:
        await update.message.reply_text("Формат ЧЧ:ММ или «не знаю»")
        return P_TIME
    ctx.user_data["p_bh"] = r[0]
    await update.message.reply_text("Город рождения (напр. Москва)")
    return P_CITY


async def _save_partner(update, ctx, off, lat, lon, city):
    pid = db.add_partner(update.effective_user.id, ctx.user_data["p_name"],
                         ctx.user_data["p_by"], ctx.user_data["p_bm"],
                         ctx.user_data["p_bd"], ctx.user_data["p_bh"],
                         off, lat, lon, city,
                         relation=ctx.user_data.get("p_rel"))
    kb = [[InlineKeyboardButton("💞 Посмотреть совместимость",
                                callback_data=f"syn_{pid}")],
          [InlineKeyboardButton("👥 Мои люди", callback_data="syn_menu")]]
    await update.message.reply_text("Добавил! 👇",
                                    reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END


async def p_city(update, ctx):
    city = (update.message.text or "").strip()
    if not city:
        await update.message.reply_text(
            "\U0001f3d9 Напиши город рождения партнёра текстом, например: Киев")
        return P_CITY
    found = cities.lookup(city)
    if found:
        lat, lon, tz = found
        by, bm, bd = ctx.user_data["p_by"], ctx.user_data["p_bm"], ctx.user_data["p_bd"]
        bh = ctx.user_data["p_bh"]
        off = geo.offset_hours(tz, by, bm, bd, bh)
        if off is None:
            off = 0.0
        return await _save_partner(update, ctx, off, lat, lon, city)
    g = None
    try:
        g = await geo.geocode(city)
    except Exception as e:
        log.warning("geocode failed: %s", e)
    if g:
        by, bm, bd = ctx.user_data["p_by"], ctx.user_data["p_bm"], ctx.user_data["p_bd"]
        bh = ctx.user_data["p_bh"]
        off = geo.offset_hours(g["tz"], by, bm, bd, bh)
        if off is None:
            off = 0.0
        return await _save_partner(update, ctx, off, g["lat"], g["lon"],
                                   g.get("label", city))
    ctx.user_data["p_city"] = city
    _tzkb = InlineKeyboardMarkup([
        [InlineKeyboardButton("МСК +3", callback_data="ptzpreset_3"),
         InlineKeyboardButton("ЕКБ +5", callback_data="ptzpreset_5"),
         InlineKeyboardButton("НСК +7", callback_data="ptzpreset_7")]])
    await update.message.reply_text(
        "Не нашёл город. Выбери часовой пояс кнопкой 👇\n"
        "или напиши смещение от UTC числом (например, 3).",
        reply_markup=_tzkb)
    return P_OFFSET


async def p_offset(update, ctx):
    try:
        off = float(update.message.text.strip().replace(",", "."))
    except ValueError:
        await update.message.reply_text("Нужно число, напр. 3")
        return P_OFFSET
    if not (-12 <= off <= 14):
        await update.message.reply_text(
            "Часовой пояс должен быть от -12 до +14. Напр. 3")
        return P_OFFSET
    return await _save_partner(update, ctx, off, None, None,
                               ctx.user_data.get("p_city"))


async def p_offset_preset(update, ctx):
    q = update.callback_query
    await q.answer()
    try:
        off = float(q.data.split("_")[1])
    except Exception:
        off = 0.0
    uid = q.from_user.id
    pid = db.add_partner(uid, ctx.user_data["p_name"],
                         ctx.user_data["p_by"], ctx.user_data["p_bm"],
                         ctx.user_data["p_bd"], ctx.user_data["p_bh"],
                         off, None, None, ctx.user_data.get("p_city"),
                         relation=ctx.user_data.get("p_rel"))
    kb = [[InlineKeyboardButton("💞 Посмотреть совместимость",
                                callback_data=f"syn_{pid}")],
          [InlineKeyboardButton("👥 Мои люди", callback_data="syn_menu")]]
    await q.message.reply_text("Добавил! 👇", reply_markup=InlineKeyboardMarkup(kb))
    return ConversationHandler.END


def _compat_top_spheres(syn, n=3):
    """Топ-N реальных сфер совместимости (без подтасовки): (название, %)."""
    try:
        items = sorted(syn["themes"].items(), key=lambda x: -x[1])[:n]
        return [(content.SYN_THEME_RU.get(t, t), int(v)) for t, v in items]
    except Exception:
        return []


def _compat_fact(syn):
    """Один реальный ключевой аспект из карт пары — настоящий вау-факт."""
    try:
        hits = syn.get("hits") or []
        harm = [h for h in hits if h[3] in engine.HARMONIOUS]
        h = (harm or hits)[0]
        return (content.PLANET_RU.get(h[0], h[0]) + " " + str(h[2]).lower() +
                " " + content.PLANET_RU.get(h[1], h[1]))
    except Exception:
        return ""


def _compat_key(birth_a, birth_b):
    """Ключ кэша ИИ-разбора пары — по данным рождения обеих карт (без имён),
    чтобы повторное открытие той же пары отдавалось из кэша, а не из ИИ."""
    def sig(b):
        return "%s.%s.%s.%s.%s" % (b.get("year"), b.get("month"), b.get("day"),
                                   b.get("hour"), b.get("ut_offset"))
    parts = sorted([sig(birth_a), sig(birth_b)])
    return "compat:" + "|".join(parts)


async def _send_compat_ai(msg, ctx, uid, birth_a, birth_b, name_a, name_b, kb,
                          refund_ref=None):
    """Платный детальный разбор: ИИ САМ честно считает % и разбирает по сферам.
    Результат кэшируется — повторное открытие НЕ уходит в ИИ повторно."""
    key = _compat_key(birth_a, birth_b)
    data = None
    cached = db.cache_get(key)
    if cached:
        data = ai.compat_from_cache(cached)
        if not data or not data.get("sections"):
            data = None
    if data is None:
        if not ai.enabled():
            await msg.reply_text(
                "\u26a0\ufe0f Детальный разбор пары временно недоступен. "
                "Попробуй позже \U0001f64f",
                reply_markup=InlineKeyboardMarkup(kb))
            return
        A = await build_chart_async(birth_a)
        Bc = await build_chart_async(birth_b)
        syn = await synastry_async(A, Bc)
        facts = engine.synastry_aspects_facts(syn, name_a, name_b)
        _ph, _sp = await _spin(msg, "Разбираю вашу пару")
        data = await ai.compat_full_reading(facts, name_a, name_b)
        await _done(_ph, _sp)
        if not data or not data.get("sections"):
            _rn = ""
            if refund_ref and (not is_admin(uid)) and \
                    db.has_unlock(uid, "syn", str(refund_ref)):
                if db.refund_unlock_or_skip(
                        uid, "syn", str(refund_ref), PRICE_SYNASTRY,
                        "fail:syn:" + str(refund_ref),
                        "Возврат: разбор пары не собрался"):
                    _rn = ("\n\n\U0001f48e Вернули " + str(PRICE_SYNASTRY) +
                           "\u20bd на баланс — открой разбор чуть позже, "
                           "это уже бесплатно.")
            _rows = []
            if refund_ref:
                _rows.append([InlineKeyboardButton(
                    "🔁 Повторить", callback_data="syn_" + str(refund_ref))])
            _rows.extend(kb)
            await msg.reply_text(
                "\u26a0\ufe0f Звёзды сейчас перегружены и разбор пары пока не "
                "собрался \u2014 попробуй ещё раз через пару минут \U0001f64f" + _rn,
                reply_markup=InlineKeyboardMarkup(_rows))
            return
        db.cache_set(key, data.get("raw") or "")
    sections = data.get("sections") or []
    if refund_ref:
        db.claim_delivery(uid, "syn", str(refund_ref))
    overall = data.get("overall")
    if overall is not None:
        await msg.reply_text(
            "\U0001f49e " + name_a + " \u00d7 " + name_b + " \u2014 совместимость " +
            str(overall) + "%  " + engine._bar(overall))
    for i, chunk in enumerate(sections):
        last = (i == len(sections) - 1)
        await msg.reply_text(
            chunk, reply_markup=InlineKeyboardMarkup(kb) if last else None)
        await asyncio.sleep(0.3)


@single_flight
async def run_synastry(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    pid = int(q.data.split("_")[1])
    birth = db.user_birth(uid)
    p = _owned_partner(uid, pid)  # АУДИТ-ФИКС 1.6
    if not birth or not p:
        await q.message.reply_text("Не хватает данных. /start или добавь человека заново.")
        return
    pbirth = db.partner_birth(p)
    # Карточка-тизер считается математикой по картам — ИИ для неё НЕ нужен,
    # поэтому показываем её ВСЕГДА (и бесплатно, и платно, и когда ИИ недоступен).
    A = await build_chart_async(birth)
    Bc = await build_chart_async(pbirth)
    syn = await synastry_async(A, Bc)
    _card = await asyncio.to_thread(
        media.compat_card_png, "Ты", p["name"], syn["overall"],
        _compat_tagline(syn["overall"]), username=_uname_of(uid),
        spheres=_compat_top_spheres(syn), fact=_compat_fact(syn))
    await _send_card(q.message, _card,
                     "💞 Совместимость: " + str(syn["overall"]) + "%",
                     kb=_share_card_kb("Наша совместимость " +
                                       str(syn["overall"]) + "% 💞 Проверь свою!"),
                     ctx=ctx, share_text="Наша совместимость " +
                     str(syn["overall"]) + "% 💞")
    full = has_full(uid) or db.has_unlock(uid, "syn", str(pid))
    if full:
        kb = [[InlineKeyboardButton("📤 Поделиться",
                                    url=share_link("Узнал свою астро-совместимость 💞 Проверь свою!"))],
              [_setmain_button(uid, pid)],
              [InlineKeyboardButton("⬅️ Мои люди", callback_data="syn_menu")]]
        await _send_compat_ai(q.message, ctx, uid, birth, pbirth, "Ты",
                              p["name"], kb, refund_ref=str(pid))
        return
    kb = [[InlineKeyboardButton(
        "🔓 Детальный разбор пары (" + str(PRICE_SYNASTRY) + "⭐)",
        callback_data="buysyn_" + str(pid))]]
    if db.get_balance(uid) >= PRICE_SYNASTRY:
        kb.append([InlineKeyboardButton(
            "💎 Оплатить с баланса (" + str(PRICE_SYNASTRY) + "₽)",
            callback_data="paybal_syn_" + str(pid))])
    if db.get_referral_credits(uid) >= CREDITS_SYN:
        kb.append([InlineKeyboardButton(
            "🎟️ Открыть за " + str(CREDITS_SYN) + " бонусов",
            callback_data="credsyn_" + str(pid))])
    kb.append([_setmain_button(uid, pid)])
    kb.append([InlineKeyboardButton("⬅️ Мои люди", callback_data="syn_menu")])
    _ctz = ""
    if ai.enabled():
        try:
            _ctz = await ai.compat_teaser(
                engine.synastry_aspects_facts(syn, "Ты", p["name"]),
                "Ты", p["name"])
        except Exception:
            _ctz = ""
    _body = "💞 Ваша совместимость — " + str(syn["overall"]) + "% уже на карточке выше.\n"
    if _ctz:
        _body += "\n" + _ctz + "\n"
    _body += texts.SYN_PAYWALL
    db.log_event(uid, "syn", "view_paywall")
    await q.message.reply_text(_body, reply_markup=InlineKeyboardMarkup(kb))


async def show_compat_link(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not db.user_birth(uid):
        await q.message.reply_text("Сначала заполним твою карту 👇", reply_markup=_need_birth_kb())
        return
    link = bot_link("compat_" + str(uid))
    share = share_link(
        "Давай проверим нашу астро-совместимость? 💞 Жми — узнаешь:",
        "compat_" + str(uid))
    txt = texts.COMPAT_LINK.format(link=link)
    kb = [[InlineKeyboardButton("📤 Отправить другу", url=share)]]
    await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb))


def _ensure_partner(owner_id, other_uid):
    ou = db.get_user(other_uid)
    if not ou or ou.get("birth_year") is None:
        return
    name = ou.get("name") or "Друг"
    for p in db.list_partners(owner_id):
        if (p.get("birth_year") == ou.get("birth_year") and
                p.get("birth_month") == ou.get("birth_month") and
                p.get("birth_day") == ou.get("birth_day") and
                (p.get("name") or "") == name):
            return
    db.add_partner(owner_id, name, ou["birth_year"], ou["birth_month"],
                   ou["birth_day"], ou.get("birth_hour") or 12.0,
                   ou.get("ut_offset") or 0.0, ou.get("lat"), ou.get("lon"),
                   ou.get("city"), ou.get("tz"))


@single_flight
async def run_user_compat(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    other = int(q.data.split("_")[1])
    b1 = db.user_birth(uid)
    b2 = db.user_birth(other)
    if not b1:
        await q.message.reply_text("Сначала заполним твою карту 👇", reply_markup=_need_birth_kb())
        return
    if not b2:
        await q.message.reply_text(
            "Тот, кто тебя пригласил, ещё не заполнил свою карту 🤷")
        return
    A = await build_chart_async(b1)
    Bc = await build_chart_async(b2)
    syn = await synastry_async(A, Bc)
    ou = db.get_user(other)
    oname = (ou.get("name") if ou else None) or "другом"
    teaser = ("Это превью. Детальный разбор — честная оценка в %, 4 сферы и советы для вашей пары, открывается в разделе «💞 Совместимость».")
    _ensure_partner(uid, other)
    _ensure_partner(other, uid)
    myname = (db.get_user(uid) or {}).get("name") or "Кто-то"
    _card = await asyncio.to_thread(media.compat_card_png, myname if myname != "Кто-то" else "Ты", oname,
                                  syn["overall"], _compat_tagline(syn["overall"]),
                                  username=_uname_of(uid),
                                  spheres=_compat_top_spheres(syn),
                                  fact=_compat_fact(syn))
    try:
        db.save_compat_result(uid, other, oname, syn["overall"])
        db.save_compat_result(other, uid, myname, syn["overall"])
    except Exception:
        pass
    await _send_card(q.message, _card,
                     "💞 Ваша совместимость: " + str(syn["overall"]) + "%",
                     kb=_share_card_kb("Наша совместимость " +
                                       str(syn["overall"]) + "% 💞 Проверь свою!"),
                     ctx=ctx, share_text="Наша совместимость " +
                     str(syn["overall"]) + "% 💞")
    share = share_link(
        "Наша совместимость " + str(syn["overall"]) + "%! Проверь свою 🔮")
    try:
        _ccount = db.compat_count(uid)
    except Exception:
        _ccount = 1
    if _ccount < 3:
        _left = 3 - _ccount
        game_line = "\n\n🎮 До открытия рейтинга осталось: " + str(_left) + " " + _checks_word(_left) + ". Позови ещё людей!"
    else:
        game_line = "\n\n🏆 Твой рейтинг совместимостей открыт — смотри, кто в топе."
    # АУДИТ-ФИКС UX 2.3: убрали дубль-кнопку (обе вели на syn_menu).
    kb = [[InlineKeyboardButton("💞 Полный разбор пары", callback_data="syn_menu")],
          [InlineKeyboardButton("🏆 Мой топ совместимостей", callback_data="compat_top")],
          [InlineKeyboardButton("📤 Поделиться", url=share)]]
    await q.message.reply_text(
        "💞 Совместимость с " + oname + ": " + str(syn["overall"]) + "%  " +
        engine._bar(syn["overall"]) + "\n\n" + teaser +
        "\n\n👤 " + oname + " теперь в твоём списке «💞 Совместимость» — "
        "вернуться к разбору можно в любой момент." + game_line,
        reply_markup=InlineKeyboardMarkup(kb))
    # АУДИТ-ФИКС 3.1: шлём карточку пары ОБОИМ + кнопка «Проверь свою пару»
    # — каждая пара порождает двух амбассадоров (виральный цикл).
    try:
        _oshare = share_link(
            "Наша совместимость " + str(syn["overall"]) + "%! Проверь свою 🔮",
            "compat_" + str(other))
        _okb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💞 Проверь свою пару", url=_oshare)],
            [InlineKeyboardButton("💞 Мои совместимости", callback_data="syn_menu")]])
        try:
            _ocard = await asyncio.to_thread(
                media.compat_card_png, oname if oname != "другом" else "Ты",
                myname, syn["overall"], _compat_tagline(syn["overall"]),
                username=_uname_of(other),
                spheres=_compat_top_spheres(syn), fact=_compat_fact(syn))
        except Exception:
            _ocard = None
        if _ocard is not None:
            try:
                import io as _io
                await ctx.bot.send_photo(
                    other, photo=_io.BytesIO(_ocard),
                    caption="💞 " + myname + " проверил(а) совместимость с тобой — " +
                    str(syn["overall"]) + "%!", reply_markup=_okb)
            except Exception:
                await ctx.bot.send_message(
                    other,
                    "💞 " + myname + " проверил(а) совместимость с тобой — " +
                    str(syn["overall"]) + "%! Теперь " + myname + " в твоём списке "
                    "«💞 Совместимость».", reply_markup=_okb)
        else:
            await ctx.bot.send_message(
                other,
                "💞 " + myname + " проверил(а) совместимость с тобой — " +
                str(syn["overall"]) + "%! Теперь " + myname + " в твоём списке "
                "«💞 Совместимость».", reply_markup=_okb)
    except Exception:
        pass


# ---------- прогноз на неделю ----------
@single_flight
async def show_week(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    if not has_full(uid):
        kb = [[InlineKeyboardButton(
            "⭐ Полная карта · разбор",
            callback_data="natal")]]
        await q.message.reply_text(
            texts.WEEK_PAYWALL,
            reply_markup=InlineKeyboardMarkup(kb))
        return
    chart = await build_chart_async(birth)
    if ai.enabled():
        _ph, _sp = await _spin(q.message, "Считаю твою неделю")
        secs = await ai.week_reading(engine.chart_facts(chart))
        await _done(_ph, _sp)
        if secs:
            for c in secs:
                await q.message.reply_text(c)
                await asyncio.sleep(0.3)
            return
        await q.message.reply_text(
            "⚠️ Звёзды сейчас перегружены и не собрали прогноз на неделю — "
            "попробуй ещё раз через пару минут 🙏",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔁 Повторить", callback_data="week")],
                [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))
        return
    await q.message.reply_text(
        "⚠️ Прогноз на неделю временно недоступен. "
        "Попробуй позже 🙏")


# ---------- транзиты ----------
@single_flight
async def show_transit(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    chart = await build_chart_async(birth)
    share = share_link("Смотрю свои астро-транзиты на сегодня 🪐 А ты?")
    share_kb = InlineKeyboardMarkup([[InlineKeyboardButton("📤 Поделиться", url=share)]])
    if has_full(uid) and ai.enabled():
        _ph, _sp = await _spin(q.message, "Смотрю твои транзиты")
        out = await ai.transit_reading(
            engine.chart_facts(chart) + "\n\n" + extras.transit_facts(chart))
        await _done(_ph, _sp)
        if out:
            myname = (db.get_user(uid) or {}).get("name") or ""
            today_str = datetime.date.today().strftime("%d.%m.%Y")
            _card = await asyncio.to_thread(
                media.daily_card_png, myname, today_str, _headline(out),
                "транзиты на сегодня", title="ТРАНЗИТЫ", username=_uname_of(uid))
            await _send_card(q.message, _card,
                             "🪐 Транзиты на сегодня · " + today_str,
                             kb=_share_card_kb("Мои транзиты на сегодня 🪐"),
                             ctx=ctx, share_text="Мои транзиты на сегодня 🪐")
            await q.message.reply_text("🪐 Твои транзиты сегодня\n\n" + out,
                                       reply_markup=share_kb)
            return
    if not has_full(uid):
        db.log_event(uid, "natal", "view_paywall")
        kb = [[InlineKeyboardButton(
            "🔓 Полная карта · " + str(PRICE_NATAL) + "⭐",
            callback_data="buy_natal")]]
        if db.get_balance(uid) >= PRICE_NATAL:
            kb.append([InlineKeyboardButton(
                "💎 Оплатить с баланса (" + str(PRICE_NATAL) + "₽)",
                callback_data="paybal_natal")])
        if db.get_referral_credits(uid) >= CREDITS_NATAL:
            kb.append([InlineKeyboardButton(
                "🎟️ Открыть за " + str(CREDITS_NATAL) + " бонусов",
                callback_data="crednatal")])
        kb.append([InlineKeyboardButton("📤 Поделиться", url=share)])
        kb.append([InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")])
        await q.message.reply_text(
            "🪐 Транзиты на сегодня — это твоя личная «погода дня»: где повезёт, "
            "а где лучше притормозить. Они входят в полный доступ к натальной "
            "карте (открывается один раз — остаётся навсегда).",
            reply_markup=InlineKeyboardMarkup(kb))
        return
    await q.message.reply_text(
        "⚠️ Звёзды сейчас перегружены и не собрали транзиты — "
        "попробуй ещё раз через пару минут 🙏",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔁 Повторить", callback_data="transit")],
            [InlineKeyboardButton("📤 Поделиться", url=share)],
            [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))


# ---------- фаза Луны ----------
async def show_moon(update, ctx):
    q = update.callback_query
    await q.answer()
    text = extras.moon_phase_text()
    if ai.enabled():
        try:
            adv = await ai.tool_advice("Луна сегодня:\n" + text)
        except Exception:
            adv = ""
        if adv:
            text += "\n\n💫 " + adv
    await q.message.reply_text(text, reply_markup=main_menu())


# ---------- ретроградные планеты ----------
async def show_retro(update, ctx):
    q = update.callback_query
    await q.answer()
    text = extras.retro_text()
    if ai.enabled():
        try:
            adv = await ai.tool_advice("Ретроградные планеты сейчас:\n" + text)
        except Exception:
            adv = ""
        if adv:
            text += "\n\n💫 " + adv
    await q.message.reply_text(text, reply_markup=main_menu())


# ---------- нумерология ----------
@single_flight
async def show_numerology(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним дату рождения 👇", reply_markup=_need_birth_kb())
        return
    text, n = extras.life_path_text(birth["year"], birth["month"], birth["day"])
    out = None
    if ai.enabled() and has_full(uid):
        facts = ("Дата рождения: %02d.%02d.%d\nЧисло жизненного пути: %d"
                 % (birth["day"], birth["month"], birth["year"], n))
        out = await ai.numerology_reading(facts)
    await q.message.reply_text(text, reply_markup=None if out else main_menu())
    if out:
        await q.message.reply_text("🔢 Детальный разбор:\n\n" + out,
                                   reply_markup=main_menu())


# ---------- быстрая совместимость по знакам ----------
def _sign_kb(prefix):
    rows, row = [], []
    for i, s in enumerate(astro.SIGNS):
        row.append(InlineKeyboardButton(s, callback_data=prefix + "_" + str(i)))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(rows)


async def zsign_start(update, ctx):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(
        "💑 Быстрая совместимость по знакам.\nВыбери ПЕРВЫЙ знак:",
        reply_markup=_sign_kb("za"))


async def zsign_a(update, ctx):
    q = update.callback_query
    await q.answer()
    i = q.data.split("_")[1]
    await q.message.reply_text("Теперь выбери ВТОРОЙ знак:",
                               reply_markup=_sign_kb("zb_" + i))


async def zsign_b(update, ctx):
    q = update.callback_query
    await q.answer()
    parts = q.data.split("_")
    i, j = int(parts[1]), int(parts[2])
    txt = extras.zodiac_compat(astro.SIGNS[i], astro.SIGNS[j])
    share = share_link("Узнал свою совместимость по знакам — проверь свою! 🔮")
    kb = [[InlineKeyboardButton("📤 Поделиться ботом", url=share)],
          [InlineKeyboardButton("💞 Точная синастрия", callback_data="syn_menu")]]
    await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb))


# ---------- рефералка / приглашения ----------
def _badge(n):
    if n >= 50:
        return "🏆 Легенда (50+)"
    if n >= 20:
        return "💎 Амбассадор (20+)"
    if n >= 10:
        return "🌟 Звезда (10+)"
    if n >= 5:
        return "🔥 Активист (5+)"
    if n >= 1:
        return "🌱 Новичок"
    return "— (пока нет приглашений)"


def _invite_text_kb(uid):
    # compat_-ссылка — дефолтная кнопка шеринга: двусторонняя (друг
    # сразу видит совместимость с пригласившим) и ОДНОВРЕМЕННО засчитывает
    # реферала (в start(): compat → ref). То есть compat шире чем ref_.
    link = bot_link("compat_" + str(uid))
    n = db.count_referrals(uid)
    credits = db.get_referral_credits(uid)
    share = share_link(
        "🔮 Узнай нашу астро-совместимость! Крутой бот-астролог: считает "
        "настоящую натальную карту, совместимость и даёт прогнозы!",
        payload="compat_" + str(uid))
    unlocked = (n >= 1)
    status = (texts.INVITE_STATUS_ON if unlocked else texts.INVITE_STATUS_OFF)
    txt = texts.INVITE.format(status=status, n=n, badge=_badge(n), link=link)
    kb = [[InlineKeyboardButton("📤 Поделиться ботом", url=share)],
          [InlineKeyboardButton("🏆 Рейтинг приглашений", callback_data="top")]]
    return txt, InlineKeyboardMarkup(kb)


async def show_invite(update, ctx):
    q = update.callback_query
    await q.answer()
    txt, kb = _invite_text_kb(q.from_user.id)
    await q.message.reply_text(txt, reply_markup=kb)


async def cmd_invite(update, ctx):
    txt, kb = _invite_text_kb(update.effective_user.id)
    await update.message.reply_text(txt, reply_markup=kb)


def _top_text():
    rows = db.top_referrers(10)
    if not rows:
        return "🏆 Пока никто не приглашал друзей. Стань первым! 🎁"
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 Топ по приглашениям:\n"]
    for idx, r in enumerate(rows):
        nm = r["name"] or (("@" + r["username"]) if r["username"] else "Пользователь")
        m = medals[idx] if idx < 3 else (str(idx + 1) + ".")
        lines.append(m + " " + nm + " — " + str(r["count"]))
    return "\n".join(lines)


async def show_top(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton("🎁 Пригласить друзей", callback_data="invite")]]
    await q.message.reply_text(_top_text(), reply_markup=InlineKeyboardMarkup(kb))


async def cmd_top(update, ctx):
    await update.message.reply_text(_top_text())


# ---------- профиль ----------
def _profile_text(uid):
    u = db.get_user(uid)
    birth = db.user_birth(uid)
    lines = ["👤 Твой профиль\n"]
    if u and u.get("name"):
        lines.append("Имя: " + str(u["name"]))
    if birth:
        lines.append("🎂 Рождение: %02d.%02d.%d"
                     % (birth["day"], birth["month"], birth["year"]))
        if u and u.get("city"):
            lines.append("📍 Город: " + str(u["city"]))
    else:
        lines.append("Данные рождения не заданы — нажми /start.")
    if is_admin(uid):
        lines.append("⭐ Статус: 👑 Админ (всё бесплатно)")
    elif has_full(uid):
        lines.append("⭐ Статус: Полный доступ открыт ✅ (разбор натальной карты)")
    else:
        lines.append("⭐ Статус: бесплатный")
    n = db.count_referrals(uid)
    credits = db.get_referral_credits(uid)
    lines.append("👥 Приглашено: " + str(n) + "   🎟️ Бонусов: " + str(credits))
    lines.append("💎 Баланс: " + str(db.get_balance(uid)) + "₽   🤝 С друзей: " +
                 str(db.ref_earned(uid)) + "₽")
    si = db.streak_info(uid)
    if si["count"]:
        lines.append("🔥 Стрик: " + str(si["count"]) + " дн. (рекорд " +
                     str(si["best"]) + ")")
    if u and u.get("daily_optin"):
        h = db.get_daily_hour(uid)
        hh = h if h is not None else DAILY_HOUR
        _loc = int((hh + _user_utc_offset(u)) % 24)
        lines.append("💌 Послание дня: авто в %02d:00 (твоё время)  (/settime)" % _loc)
    else:
        lines.append("💌 Послание дня: авто-рассылка выкл  (/daily_on)")
    lines.append("\nИзменить данные рождения — кнопка ниже или /edit")
    return "\n".join(lines)


def profile_menu():
    kb = [[InlineKeyboardButton("✏️ Изменить данные рождения",
                                callback_data="editbirth")],
          [InlineKeyboardButton("💎 Баланс и пополнение", callback_data="balance")]]
    kb += main_menu().inline_keyboard
    return InlineKeyboardMarkup(kb)


async def show_profile(update, ctx):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(_profile_text(q.from_user.id),
                               reply_markup=profile_menu())


async def cmd_me(update, ctx):
    await update.message.reply_text(_profile_text(update.effective_user.id),
                                    reply_markup=profile_menu())


# ---------- Написать астрологу (ЖИВОЙ астролог, цена из ASTROLOGER_PRICE) ----------
async def ask_human(update, ctx):
    """Главная кнопка «Написать астрологу» → живой астролог (ASTROLOGER_URL).
    Продаём персональный детальный разбор. Это НЕ ИИ-вопросы (те — «Уточнения»)."""
    q = update.callback_query
    await q.answer()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✍️ Написать астрологу", url=ASTROLOGER_URL)],
        [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]])
    await q.message.reply_text(
        "🔮 Личный разбор от астролога\n\n"
        "Бот считает настоящую натальную карту — но если хочешь разложить себя "
        "ДО ТАЛОГО, вручную и с живым астрологом: глубокие связки, ответы на твои "
        "личные вопросы и нюансы, которые не уместить в авто-разбор.\n\n"
        "🌟 Полный детальный разбор натальной карты — " + ASTROLOGER_PRICE + ".\n"
        "Пишешь напрямую — получаешь персональный разбор и сопровождение.\n\n"
        "Жми кнопку ниже 👇",
        reply_markup=kb)


# ---------- Уточнения: ИИ-вопросы по карте (в подписке ASTRO) ----------
async def ask_start(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not db.user_birth(uid):
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return ConversationHandler.END
    if not has_sub(uid):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("⭐ Открыть в подписке ASTRO", callback_data="astro")],
            [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]])
        await q.message.reply_text(
            "🔎 Уточнения по твоей карте\n\n"
            "Спроси что угодно — про любовь, работу, деньги или важный выбор. "
            "И главное — узнай ЛУЧШИЙ ДЕНЬ: когда начать, подписать, признаться, "
            "выйти на сделку (хорар и выбор дат).\n\n"
            "Это часть подписки ⭐ ASTRO — до " + str(ASTRO_Q_PER_DAY) +
            " вопросов в день.", reply_markup=kb)
        return ConversationHandler.END
    day = datetime.date.today().isoformat()
    left = ASTRO_Q_PER_DAY - db.feature_count_today(uid, "astro_q", day)
    if left <= 0 and not is_admin(uid):
        await q.message.reply_text(
            "На сегодня вопросы закончились (лимит " + str(ASTRO_Q_PER_DAY) +
            "/день). Возвращайся завтра 🌙", reply_markup=main_menu())
        return ConversationHandler.END
    ctx.user_data["awaiting_q"] = True
    await q.message.reply_text(
        "💬 Задай свой вопрос одним сообщением — про твою карту, отношения, "
        "работу или ЛУЧШИЙ ДЕНЬ для важного шага. Отвечу по твоей карте.\n\n"
        "Осталось сегодня: " + str(left) + " из " + str(ASTRO_Q_PER_DAY))
    return ConversationHandler.END


# ---------- промокоды ----------
async def cmd_promo(update, ctx):
    if not ctx.args:
        await update.message.reply_text("Введи промокод: /promo КОД")
        return
    res = db.redeem_promo(ctx.args[0], update.effective_user.id)
    if not res["ok"]:
        msg = {"not_found": "Такого промокода нет.",
               "already": "Ты уже активировал этот промокод.",
               "exhausted": "Промокод исчерпан."}.get(
                   res["reason"], "Не удалось активировать.")
        await update.message.reply_text("⚠️ " + msg)
        return
    if res["kind"] == "pro":
        db.grant_pro(update.effective_user.id)
        await update.message.reply_text(
            "🎉 Полный доступ открыт — разбор натальной карты и все функции "
            "теперь твои!",
            reply_markup=main_menu())
    else:
        cn = res["days"] or 1
        db.add_referral_credit(update.effective_user.id, cn)
        await update.message.reply_text(
            "🎉 Начислено бонусов: " + str(cn) + " 🎟️",
            reply_markup=main_menu())


async def cmd_newpromo(update, ctx):
    if update.effective_user.id != ADMIN_ID:
        return
    a = ctx.args
    if len(a) < 2:
        await update.message.reply_text(
            "Создать промокод:\n/newpromo КОД pro 30 100\n"
            "(КОД, тип pro|credits, число дней/бонусов, лимит активаций)")
        return
    code = a[0]
    kind = a[1] if a[1] in ("pro", "credits") else "pro"
    days = int(a[2]) if len(a) > 2 and a[2].lstrip("-").isdigit() else 30
    mx = int(a[3]) if len(a) > 3 and a[3].lstrip("-").isdigit() else 100
    code = db.create_promo(code, kind, days, mx)
    await update.message.reply_text(
        "✅ Промокод " + code + " создан: " + kind + ", " + str(days) +
        ", лимит " + str(mx) + ".\nАктивация: /promo " + code)


# ---------- время рассылки ----------
def _user_utc_offset(u):
    """Текущий сдвиг таймзоны пользователя от UTC в часах (напр. +5 для Екб).
    Берём IANA-таймзону пользователя (учёт летнего времени), иначе —
    сдвиг рождения как запасной вариант, иначе UTC."""
    if u:
        tz = u.get("tz")
        if tz:
            now = datetime.datetime.utcnow()
            off = geo.offset_hours(tz, now.year, now.month, now.day, now.hour)
            if off is not None:
                return off
        uo = u.get("ut_offset")
        if uo is not None:
            try:
                return float(uo)
            except Exception:
                pass
    return 0.0


async def cmd_settime(update, ctx):
    uid = update.effective_user.id
    if not ctx.args or not ctx.args[0].lstrip("-").isdigit():
        await update.message.reply_text(texts.SETTIME_USAGE)
        return
    h = int(ctx.args[0])
    if not (0 <= h <= 23):
        await update.message.reply_text("Час должен быть от 0 до 23.")
        return
    # h — ЛОКАЛЬНЫЙ час пользователя; в БД храним час по UTC для рассылки.
    off = _user_utc_offset(db.get_user(uid))
    utc_h = int((h - off) % 24)
    db.set_daily_hour(uid, utc_h)
    db.set_daily_optin(uid, True)
    await update.message.reply_text(texts.SETTIME_DONE.format(hour=h))


# ---------- помощь ----------
async def cmd_help(update, ctx):
    txt = texts.HELP
    await update.message.reply_text(txt, reply_markup=main_menu())


async def _natal_extras(q):
    kb = [[InlineKeyboardButton("💎 Сильные/слабые планеты", callback_data="dignities")],
          [InlineKeyboardButton("📄 Скачать PDF", callback_data="natal_pdf")],
          [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
    await q.message.reply_text("Ещё по твоей карте 👇",
                               reply_markup=InlineKeyboardMarkup(kb))


_NSEC_TITLES = {
    "love": "\u2764\ufe0f Любовь и отношения",
    "career": "\U0001f4bc Карьера и деньги",
    "mind": "\U0001f9e0 Личность и ум",
    "soul": "\U0001f319 Эмоции и душа",
    "karma": "\U0001f52e Глубина и карма",
}


async def _natal_sections_kb(msg):
    """Кнопки-разделы после «Общего» — глубже по запросу, а не стеной."""
    # АУДИТ-ФИКС UX 2.5: группируем по 2 в ряд — компактнее.
    kb = [
        [InlineKeyboardButton("❤️ Любовь", callback_data="nsec_love"),
         InlineKeyboardButton("💼 Карьера и деньги", callback_data="nsec_career")],
        [InlineKeyboardButton("🧠 Личность и ум", callback_data="nsec_mind"),
         InlineKeyboardButton("🌙 Эмоции и душа", callback_data="nsec_soul")],
        [InlineKeyboardButton("🔮 Глубина и карма", callback_data="nsec_karma"),
         InlineKeyboardButton("💎 Сильные/слабые", callback_data="dignities")],
        [InlineKeyboardButton("📄 Скачать PDF", callback_data="natal_pdf"),
         InlineKeyboardButton("❓ Термины", callback_data="glossary")],
        [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")],
    ]
    await msg.reply_text(
        "Хочешь глубже? Выбери раздел — разберу по запросу, без стены текста.\n"
        "❓ Непонятные слова (дома, аспекты, ретроградность) — /glossary 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def natal_more(update, ctx):
    q = update.callback_query
    await q.answer()
    await _natal_sections_kb(q.message)


@single_flight
async def natal_section(update, ctx):
    """Разбор отдельного тематического раздела натала по запросу."""
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not (has_full(uid) or db.has_unlock(uid, "natal", "self")):
        await q.message.reply_text(
            "Этот раздел доступен после покупки полного разбора натальной карты.",
            reply_markup=main_menu())
        return
    key = q.data.split("_", 1)[1]
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    title = _NSEC_TITLES.get(key, "Раздел")
    # Двойной клик / повторный заход — отдаём из кэша, без нового запроса к ИИ.
    _sec_key = _ncache_key(uid, key, birth)
    out = db.cache_get(_sec_key)
    from_cache = out is not None
    if not from_cache:
        await q.message.reply_text("🔮 Разбираю раздел: " + title + "…")
        try:
            await q.message.chat.send_action(ChatAction.TYPING)
        except Exception:
            pass
        if ai.enabled():
            chart = await build_chart_async(birth)
            try:
                out = await ai.natal_group(engine.chart_facts(chart), key)
            except Exception:
                out = None
            if out:
                db.cache_set(_sec_key, out)
    if not out:
        out = "✨ Звёзды трудятся, чтобы дать тебе точную информацию. Попробуй чуть позже 🙏"
    head = title + ("  · сохранённый разбор" if from_cache else "")
    for chunk in _msg_chunks(head + "\n\n" + out):
        await q.message.reply_text(chunk)
        await asyncio.sleep(0.2)
    kb = [[InlineKeyboardButton("⬅️ К разделам карты", callback_data="natal_more")],
          [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
    await q.message.reply_text("Ещё раздел? 👇",
                               reply_markup=InlineKeyboardMarkup(kb))


async def show_glossary(update, ctx):
    """Глоссарий астро-терминов — что значат непонятные слова."""
    if update.callback_query:
        await update.callback_query.answer()
        msg = update.callback_query.message
    else:
        msg = update.message
    _gl = list(_msg_chunks(content.glossary_text()))
    for _i, chunk in enumerate(_gl):
        await msg.reply_text(
            chunk,
            reply_markup=main_menu() if _i == len(_gl) - 1 else None)


async def show_dignities(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not (has_full(uid) or db.has_unlock(uid, "natal", "self")):
        await q.message.reply_text(
            "💎 Разбор сильных и слабых планет доступен после покупки полного разбора натальной карты.",
            reply_markup=main_menu())
        return
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    chart = await build_chart_async(birth)
    asps = engine.all_aspects(chart)
    text = interpret.dignities_report(chart, asps)
    await q.message.reply_text(text, reply_markup=main_menu())


async def show_wheel(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not (has_full(uid) or db.has_unlock(uid, "natal", "self")):
        await q.message.reply_text(
            "🖼 Карта-колесо доступна после покупки полного разбора натальной карты.",
            reply_markup=main_menu())
        return
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    if not media.available():
        await q.message.reply_text(
            "🖼 Картинка недоступна: на сервере не установлен Pillow (pip install Pillow).")
        return
    chart = await build_chart_async(birth)
    png = await asyncio.to_thread(media.chart_wheel_png, chart)
    if not png:
        await q.message.reply_text(
            "Не удалось нарисовать карту (нет подходящего шрифта на сервере).")
        return
    bio = io.BytesIO(png)
    bio.name = "chart.png"
    await q.message.reply_photo(
        bio, caption="🌌 Твоя натальная карта-колесо",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))


@single_flight
async def send_natal_pdf(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not (has_full(uid) or db.has_unlock(uid, "natal", "self")):
        await q.message.reply_text(
            "📄 PDF доступен после покупки полного разбора натальной карты.",
            reply_markup=main_menu())
        return
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    if not media.available():
        await q.message.reply_text(
            "📄 PDF недоступен: не установлен Pillow (pip install Pillow).")
        return
    chart = await build_chart_async(birth)
    # PDF собираем ТОЛЬКО из уже разобранного (общий портрет + разделы-кнопки),
    # которое лежит в кэше. Ни одного нового запроса к ИИ — токены не тратятся.
    parts = []
    missing = []
    _ov = db.cache_get(_ncache_key(uid, "overview", birth))
    if _ov:
        parts.append("**🌟 Общий портрет**\n\n" + _ov)
    else:
        missing.append("🌟 Общий портрет — открой «Моя натальная карта»")
    for _k in ("love", "career", "mind", "soul", "karma"):
        _sec = db.cache_get(_ncache_key(uid, _k, birth))
        _t = _NSEC_TITLES.get(_k, _k)
        if _sec:
            parts.append("**" + _t + "**\n\n" + _sec)
        else:
            missing.append(_t)
    if not parts:
        await q.message.reply_text(
            "📄 PDF пока собирать не из чего. Сначала открой «Моя натальная карта» "
            "и хотя бы один раздел кнопками — потом возвращайся за PDF 🙏",
            reply_markup=main_menu())
        return
    _ph, _sp = await _spin(q.message, "Собираю PDF из твоих разборов")
    _pdf_name = (db.get_user(uid) or {}).get("name") or ""
    _pdf_sub = (_pdf_name + " · " if _pdf_name else "") + datetime.date.today().strftime("%d.%m.%Y")
    pdf = await asyncio.to_thread(media.reading_pdf_bytes,
                                  "Натальная карта", parts, _pdf_sub, chart)
    await _done(_ph, _sp)
    if not pdf:
        await q.message.reply_text("Не удалось собрать PDF.")
        return
    bio = io.BytesIO(pdf)
    bio.name = "natal_chart.pdf"
    await q.message.reply_document(bio, filename="natal_chart.pdf",
                                   caption="📄 Разбор натальной карты")
    # Оповещаем: чего не хватает (надо открыть кнопками) или что вошло всё.
    if missing:
        _names = "\n".join("• " + m for m in missing)
        _kb = [[InlineKeyboardButton("📂 К разделам карты", callback_data="natal_more")],
               [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
        await q.message.reply_text(
            "ℹ️ В PDF вошло то, что уже разобрано. Пока НЕ хватает разделов:\n" +
            _names + "\n\nОткрой их кнопками в «Моя натальная карта» — каждый "
            "разбор сохранится, и при следующей сборке PDF добавится сам. "
            "Повторно токены на это не тратятся 🙏",
            reply_markup=InlineKeyboardMarkup(_kb))
    else:
        await q.message.reply_text(
            "✅ В PDF вошли все разделы: общий портрет и все 5 сфер. "
            "Полный разбор твоей карты у тебя на руках 🎉")


def signday_unlocked(uid):
    """Открыта ли авто-рассылка послания дня (награда за рефералку)."""
    try:
        return (is_admin(uid) or has_full(uid) or has_sub(uid) or
                db.count_referrals(uid) >= 1 or
                db.signday_free_window(uid))
    except Exception:
        return False


async def _build_day_message(chart, extended=False):
    """(главная мысль, тёплое послание) на сегодня по карте.

    extended=True (подписка ASTRO): расширенный прогноз (лунный календарь +
    транзиты «что делать / чего избегать»), и ВПЕРЕДИ ставится строка-триггер
    о важном транзите дня (для виральности). Базовый режим — короткий совет
    строго по транзитам (дешёвая модель), он остаётся бесплатным для виральности.
    """
    head = ""
    body = ""
    facts = ""
    try:
        facts = engine.chart_facts(chart) + "\n\n" + extras.transit_facts(chart)
    except Exception:
        facts = ""
    if not facts:
        return head, body
    if ai.enabled() or ai.cheap_enabled():
        try:
            head = await ai.daily_headline(facts)
        except Exception:
            head = ""
    if extended:
        try:
            body = await ai.day_extended(facts)
        except Exception:
            body = ""
        if not body:
            try:
                body = await ai.day_message(facts)
            except Exception:
                body = ""
        if body:
            try:
                trigger = extras.transit_alert(chart)
            except Exception:
                trigger = ""
            if trigger:
                # триггер визуально отделяем (эмодзи-якорь уже в тексте +
                # разделитель), чтобы он не сливался с прогнозом и сохранял «вау».
                body = trigger + "\n\n➖➖➖\n\n" + body
    else:
        try:
            body = await ai.day_brief(facts)
        except Exception:
            body = ""
        if not body:
            try:
                body = await ai.day_message(facts)
            except Exception:
                body = ""
    return head, body


async def _send_day_message(bot, uid, header=""):
    """Сформировать и отправить персональное послание дня."""
    birth = db.user_birth(uid)
    if not birth:
        return False
    chart = await build_chart_async(birth)
    u = db.get_user(uid)
    myname = (u or {}).get("name") or ""
    today_str = datetime.date.today().strftime("%d.%m.%Y")
    head, body = await _build_day_message(chart, extended=db.is_sub(uid))
    if not body:
        # Если послание не пришло — не отправляем «заготовку».
        return False
    card = await asyncio.to_thread(media.daily_card_png, myname, today_str, head, "послание дня",
                                title="ПОСЛАНИЕ ДНЯ")
    if card:
        bio = io.BytesIO(card)
        bio.name = "day.png"
        await bot.send_photo(uid, bio, caption="✨ Послание дня")
    await bot.send_message(
        uid, (header or ("✨ Послание дня · " + today_str + "\n\n")) + body)
    return True


async def show_forecasts(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [
        [InlineKeyboardButton("🪐 Транзиты на сегодня", callback_data="transit")],
        [InlineKeyboardButton("📅 На неделю", callback_data="week"),
         InlineKeyboardButton("☀️ Соляр (астро-год)", callback_data="solar")],
        [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")],
    ]
    await q.message.reply_text(
        "🔮 Прогнозы — выбери, что показать 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def show_tools(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [
        [InlineKeyboardButton("🌙 Фаза Луны", callback_data="moon"),
         InlineKeyboardButton("↩️ Ретрограды", callback_data="retro")],
        [InlineKeyboardButton("🔢 Нумерология", callback_data="numerology"),
         InlineKeyboardButton("💑 Совм. по знакам", callback_data="zsign")],
        [InlineKeyboardButton("🔎 Уточнения по карте", callback_data="ask"),
         InlineKeyboardButton("🏆 Рейтинг друзей", callback_data="top")],
        [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")],
    ]
    await q.message.reply_text(
        "🧩 Астро-инструменты — Луна, ретрограды, числа и быстрые расклады 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def show_signday(update, ctx):
    q = update.callback_query
    if q:
        await q.answer()
        msg = q.message
        uid = q.from_user.id
    else:
        msg = update.message
        uid = update.effective_user.id
    birth = db.user_birth(uid)
    if not birth:
        await msg.reply_text(
            "Сначала заполним данные рождения — так я составлю персональное послание дня ✨",
            reply_markup=_need_birth_kb())
        return
    unlocked = signday_unlocked(uid)
    free_used = db.signday_used_free(uid)
    share = share_link(
        "🔮 Узнай нашу совместимость! Классный бот-астролог — присылает "
        "тёплое послание на каждый день по твоей натальной карте!",
        payload="compat_" + str(uid))
    # compat_-ссылка по умолчанию (двусторонняя + засчитывает реферала).
    link = bot_link("compat_" + str(uid))
    if not unlocked and free_used:
        lock = ("🔒 Послание дня\n\n"
                "Первые дни я присылал тебе персональное послание бесплатно — "
                "чтобы это вошло в привычку 💌\n\n"
                "Чтобы оно приходило каждое утро и дальше, выбери:\n"
                "🤝 пригласи хотя бы одного друга — это бесплатно, или\n"
                "⭐ открой полный разбор натальной карты — и все функции "
                "станут твоими навсегда.\n\n"
                "🔗 Твоя ссылка для друга:\n" + link)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 Пригласить друга", url=share)],
            [InlineKeyboardButton("⭐ Открыть полный разбор",
                                  callback_data="natal")],
            [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]])
        await msg.reply_text(lock, reply_markup=kb)
        return
    chart = await build_chart_async(birth)
    u = db.get_user(uid)
    myname = (u or {}).get("name") or ""
    today_str = datetime.date.today().strftime("%d.%m.%Y")
    # Стрик: визуальный счётчик «🔥 N дней подряд» — усиливает привычку
    streak_line = ""
    try:
        st = db.touch_streak(uid, datetime.date.today().isoformat())
        if st.get("count", 0) >= 2:
            streak_line = "🔥 " + str(st["count"]) + " дней подряд с тобой!"
    except Exception:
        streak_line = ""
    head, body = await _build_day_message(chart, extended=has_sub(uid))
    if not body:
        await msg.reply_text(
            "⚠️ Звёзды сейчас перегружены и не собрали твоё послание дня — "
            "попробуй ещё раз через пару минут 🙏",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔁 Повторить", callback_data="signday")],
                [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))
        return
    card = None
    if head:
        card = await asyncio.to_thread(media.daily_card_png, myname, today_str, head,
                                streak_line or "послание дня",
                                title="ПОСЛАНИЕ ДНЯ", username=_uname_of(uid))
    _day_cap = "✨ Послание дня" + (" · " + streak_line if streak_line else "")
    await _send_card(msg, card, _day_cap,
                     kb=_share_card_kb("Моё послание дня ✨"),
                     ctx=ctx, share_text="Моё послание дня ✨")
    if not unlocked and not free_used:
        db.mark_signday_free(uid)
        cta = texts.SIGNDAY_CTA.format(link=link)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 Пригласить друга", url=share)],
            [InlineKeyboardButton("⭐ Открыть полный разбор",
                                  callback_data="natal")],
            [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]])
        await msg.reply_text(
            "✨ Послание дня · " + today_str + "\n\n" +
            (streak_line + "\n\n" if streak_line else "") + body + cta,
            reply_markup=kb)
    else:
        note = ""
        if is_admin(uid) or has_full(uid) or db.count_referrals(uid) >= 1:
            note = ("\n\n✅ Авто-послание включено — буду присылать его "
                    "каждое утро автоматически.")
        elif db.signday_free_window(uid):
            note = ("\n\n🎁 Первые 7 дней послание дня бесплатно и приходит "
                    "каждое утро. Чтобы оно осталось с тобой и дальше — "
                    "пригласи друга 🤝 или открой полный разбор ⭐")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]])
        await msg.reply_text(
            "✨ Послание дня · " + today_str + "\n\n" +
            (streak_line + "\n\n" if streak_line else "") + body + note,
            reply_markup=kb)


async def sphere_menu(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [
        [InlineKeyboardButton("❤️ Любовь", callback_data="sph_love"),
         InlineKeyboardButton("💰 Деньги", callback_data="sph_money")],
        [InlineKeyboardButton("💼 Карьера", callback_data="sph_work"),
         InlineKeyboardButton("🧘 Здоровье", callback_data="sph_health")],
    ]
    await q.message.reply_text(
        "Выбери сферу — сделаю глубокий разбор по твоей карте 🔮",
        reply_markup=InlineKeyboardMarkup(kb))


@single_flight
async def show_sphere(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    sphere = q.data.split("_", 1)[1]
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    if not has_full(uid):
        day = datetime.date.today().isoformat()
        if not db.use_feature_today(uid, "sphere", day, ASK_FREE_PER_DAY):
            await q.message.reply_text(
                "На сегодня бесплатный разбор сферы исчерпан. "
                "Полный разбор натальной карты снимает лимиты ⭐",
                reply_markup=main_menu())
            return
    chart = await build_chart_async(birth)
    titles = {"love": "❤️ Любовь", "money": "💰 Деньги",
              "work": "💼 Карьера", "health": "🧘 Здоровье"}
    await q.message.reply_text(
        "🔮 Разбираю сферу: " + titles.get(sphere, "жизнь") + "…")
    out = None
    if ai.enabled():
        out = await ai.sphere_reading(engine.chart_facts(chart), sphere)
    if not out:
        await q.message.reply_text(
            "⚠️ Звёзды сейчас перегружены и не собрали разбор сферы — "
            "попробуй ещё раз через пару минут 🙏",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔁 Повторить", callback_data=q.data)],
                [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]))
        return
    await q.message.reply_text(out, reply_markup=main_menu())


# (PRO-доступ и подписка удалены — мастер-ключ полного доступа = разбор натальной карты)


# ---------- helpers: основной партнёр + аналитика воронки ----------
def _setmain_button(uid, pid):
    """Кнопка назначения основного человека. Если основной уже назначен и это
    другой человек — показываем «заменить основного?» с шагом подтверждения."""
    cur = db.get_main_partner(uid)
    if cur and int(cur) != int(pid):
        return InlineKeyboardButton("🔄 Заменить основного человека",
                                    callback_data="askmain_" + str(pid))
    return InlineKeyboardButton("⭐ Сделать основным человеком",
                                callback_data="setmain_" + str(pid))


async def ask_main_partner_cb(update, ctx):
    """Подтверждение замены основного человека (чтобы не переключить
    мониторинг случайно)."""
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    pid = int(q.data.split("_")[1])
    p = _owned_partner(uid, pid)  # АУДИТ-ФИКС 1.6
    if not p:
        await q.message.reply_text("Не нашёл этого человека 🤷")
        return
    cur = db.get_main_partner(uid)
    cp = db.get_partner(cur) if cur else None
    cur_name = (cp.get("name") if cp else None) or "текущий человек"
    new_name = (p.get("name") if p else None) or "этот человек"
    kb = [[InlineKeyboardButton("✅ Да, сделать основным",
                                callback_data="setmain_" + str(pid))],
          [InlineKeyboardButton("⬅️ Отмена", callback_data="syn_" + str(pid))]]
    await q.message.reply_text(
        "Сейчас твой основной человек — " + cur_name + ". Заменить его на " +
        new_name + "?\n\nЕжедневный мониторинг отношений переключится на " +
        new_name + ".", reply_markup=InlineKeyboardMarkup(kb))


def _payload_feature(payload):
    """Фича для логов воронки по payload счёта."""
    p = payload or ""
    if p.startswith("unlock_natal"):
        return "natal"
    if p.startswith("unlock_syn"):
        return "syn"
    if p.startswith("sub_"):
        return "sub"
    if p.startswith("topup_"):
        return "topup"
    return "other"


def _pending_ref_from_payload(payload):
    p = payload or ""
    if p == "unlock_natal_self":
        return "natal", "self"
    if p.startswith("unlock_syn_"):
        parts = p.split("_")
        return "syn", parts[2] if len(parts) > 2 else ""
    if p.startswith("sub_"):
        return "sub", p.split("_", 1)[1] if "_" in p else "sub"
    if p.startswith("topup_"):
        return "topup", p.split("_", 1)[1] if "_" in p else "topup"
    return "other", p or "_"


async def _safe_invoice(q, ctx, title, desc, payload, stars):
    """Анти-кликерство для Stars: один свежий счёт на товар за 10 минут."""
    uid = q.from_user.id
    kind, ref = _pending_ref_from_payload(payload)
    if kind == "natal" and db.has_unlock(uid, "natal", "self"):
        await q.message.reply_text("Полная карта уже открыта ✅", reply_markup=main_menu())
        return
    if kind == "syn" and db.has_unlock(uid, "syn", str(ref)):
        await q.message.reply_text("Этот разбор уже открыт ✅", reply_markup=main_menu())
        return
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    if not db.create_pending_invoice(uid, kind, ref, ttl=600):
        await q.message.reply_text(
            "🧾 Счёт уже создан. Оплати его или подожди пару минут — новый счёт не нужен.",
            reply_markup=main_menu())
        return
    try:
        await send_invoice(ctx, uid, title, desc, payload, stars)
        db.log_event(uid, _payload_feature(payload), "click_buy")
    except Exception:
        try:
            db.clear_pending_invoice(uid, kind, ref)
        except Exception:
            pass
        raise



async def send_personality_card(msg, ctx, uid, chart, uname, birth=None):
    """AI-карта личности: без шаблонов, по фактам натальной карты, с кэшем.

    Важно: текст генерит ИИ, но в карточку попадают только короткие JSON-поля.
    Перед рендером они режутся и оборачиваются внутри media.personality_card_png.
    """
    if not media.available():
        await msg.reply_text("Картинка временно недоступна: на сервере нет Pillow.")
        return False
    if not ai.enabled():
        await msg.reply_text(
            "⚠️ Карта личности временно недоступна: ИИ не отвечает. Попробуй чуть позже 🙏")
        return False
    sig = _natal_sig(birth) if birth else "_"
    key = "personality:{}:{}".format(uid, sig)
    data = None
    cached = db.cache_get(key)
    if cached:
        try:
            import json as _json
            data = _json.loads(cached)
        except Exception:
            data = None
    if data is None:
        facts = engine.chart_facts(chart)
        try:
            data = await ai.personality_card_bits(facts)
        except Exception as e:
            log.warning("personality_card_bits failed for %s: %s", uid, e)
            data = None
        if not data:
            await msg.reply_text(
                "⚠️ Не получилось собрать карту личности без шаблонов. Проверь, что настроен AI_CHEAP_KEY, и попробуй чуть позже 🙏")
            return False
        try:
            import json as _json
            db.cache_set(key, _json.dumps(data, ensure_ascii=False))
        except Exception:
            pass
    sun = (chart.get("sun") or {}).get("sign", "")
    moon = (chart.get("moon") or {}).get("sign", "")
    asc = (chart.get("asc") or {}).get("sign", "")
    png = await asyncio.to_thread(
        media.personality_card_png,
        uname, sun, moon, asc,
        data.get("archetype", ""), data.get("gift", ""), data.get("shadow", ""),
        _uname_of(uid), data.get("essence", ""))
    if not png:
        await msg.reply_text("⚠️ Не получилось собрать картинку карты личности. Попробуй позже 🙏")
        return False
    await _send_card(msg, png, "🪞 Твоя карта личности", kb=_share_card_kb("Моя карта личности 🪞 Узнай свою!"),
                     ctx=ctx, share_text="Моя карта личности 🪞")
    return True


@single_flight
async def show_personality_card_paid(update, ctx):
    """Бесплатная AI-карта личности как shareable-картинка."""
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text(
            "Сначала заполним данные рождения — так я соберу твою карту личности ✨",
            reply_markup=_need_birth_kb())
        return
    chart = await build_chart_async(birth)
    uname = (db.get_user(uid) or {}).get("name") or ""
    ok = await send_personality_card(q.message, ctx, uid, chart, uname, birth=birth)
    if ok:
        await q.message.reply_text(
            "🪞 Готово. Это бесплатная AI-карта личности: текст собран по фактам твоей карты и сохранён в кэше.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✨ Послание дня", callback_data="signday")],
                [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")],
            ]))


def _checks_word(n):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "проверка"
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return "проверки"
    return "проверок"


def _top_compat_text(uid):
    rows = db.top_compat_results(uid, 10)
    cnt = len(rows)
    if cnt < 3:
        left = 3 - cnt
        out = [
            "🏆 Твой рейтинг совместимостей собирается",
            "",
            "Нужно 3 проверки, чтобы открыть настоящий топ:",
            "🥇 лучший match",
            "🔥 самая сильная химия",
            "🤍 где лучше дружить, а не спешить",
        ]
        if rows:
            out.append("\nУже добавлено:")
            medals = ["①", "②"]
            for i, r in enumerate(rows[:2]):
                out.append(medals[i] + " " + (r.get("other_name") or "Друг") + " — результат сохранён 🔒")
        out.append("\n🎮 Осталось: " + str(left) + " " + _checks_word(left) + ". Позови ещё людей по ссылке.")
        return "\n".join(out)
    out = ["🏆 Твой топ совместимостей открыт\n"]
    medals = ["🥇", "🥈", "🥉"]
    for i, r in enumerate(rows):
        mark = medals[i] if i < 3 else str(i + 1) + "."
        score = int(r.get("score") or 0)
        if score >= 85:
            tag = "космический match"
        elif score >= 70:
            tag = "сильная химия"
        elif score >= 55:
            tag = "есть потенциал"
        else:
            tag = "непростой урок"
        out.append(mark + " " + (r.get("other_name") or "Друг") + " — " + str(score) + "% · " + tag)
    out.append("\n🎮 Позови ещё людей и попробуй изменить топ — рейтинг обновляется после каждой проверки.")
    return "\n".join(out)


async def show_my_compat_top(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton("📤 Отправить ссылку", callback_data="compat_link")],
          [InlineKeyboardButton("💞 Проверить конкретного человека", callback_data="add_partner")],
          [InlineKeyboardButton("⬅️ Совместимость", callback_data="syn_menu")]]
    await q.message.reply_text(_top_compat_text(q.from_user.id), reply_markup=InlineKeyboardMarkup(kb))


# ---------- оплата Stars ----------
async def send_invoice(ctx, chat_id, title, desc, payload, stars):
    await ctx.bot.send_invoice(
        chat_id=chat_id, title=title, description=desc, payload=payload,
        provider_token="", currency="XTR",
        prices=[LabeledPrice(title, stars)])
    db.log_event(chat_id, _payload_feature(payload), "invoice_sent")


async def buy_natal(update, ctx):
    q = update.callback_query
    await q.answer()
    await _safe_invoice(q, ctx, "Полная натальная карта",
                        "Все планеты по знакам и ключевые аспекты",
                        "unlock_natal_self", PRICE_NATAL)


async def buy_syn(update, ctx):
    q = update.callback_query
    await q.answer()
    pid = q.data.split("_")[1]
    if not _owned_partner(q.from_user.id, pid):  # АУДИТ-ФИКС 1.6
        await q.message.reply_text("Не нашёл этого человека 🤷")
        return
    await _safe_invoice(q, ctx, "Полный разбор совместимости",
                        "Синастрия по 6 сферам и ключевым аспектам",
                        "unlock_syn_" + pid, PRICE_SYNASTRY)


async def precheckout(update, ctx):
    # АУДИТ-ФИКС 1.3: не даём купить уже открытое — иначе двойное
    # списание Stars и ручной возврат.
    q = update.pre_checkout_query
    p = q.invoice_payload or ""
    uid = q.from_user.id
    if p == "unlock_natal_self" and db.has_unlock(uid, "natal", "self"):
        db.clear_pending_payload(uid, p)
        await q.answer(ok=False, error_message="Полная карта уже открыта ✅")
        return
    if p.startswith("unlock_syn_"):
        _parts = p.split("_")
        pid = _parts[2] if len(_parts) > 2 else ""
        if pid and db.has_unlock(uid, "syn", str(pid)):
            db.clear_pending_payload(uid, p)
            await q.answer(ok=False, error_message="Этот разбор уже открыт ✅")
            return
    await q.answer(ok=True)


async def on_paid(update, ctx):
    sp = update.message.successful_payment
    uid = update.effective_user.id
    payload = sp.invoice_payload
    # АУДИТ-ФИКС 1.2: запись платежа + выдача услуги — ОДНА транзакция.
    res = db.deliver_payment(sp.telegram_payment_charge_id, uid, payload,
                             sp.total_amount)
    try:
        db.clear_pending_payload(uid, payload)
    except Exception:
        pass
    if not res.get("new"):
        # повторная доставка того же платежа — услуга уже выдана
        return
    db.log_event(uid, _payload_feature(payload), "paid")
    kind = res.get("kind")
    if kind == "topup":
        await update.message.reply_text(
            "💎 Баланс пополнен на " + str(res["amount"]) + "₽! Текущий баланс: " +
            str(res["balance"]) + "₽", reply_markup=main_menu())
        if res.get("referrer") and res.get("payout"):
            try:
                await ctx.bot.send_message(
                    res["referrer"],
                    "🤝 Твой друг пополнил баланс — тебе начислено " +
                    str(res["payout"]) + "₽ (" + str(db.REF_CASHBACK_PERCENT) +
                    "%)! Спасибо, что приводишь людей 🎉")
            except Exception:
                pass
        return
    if kind == "sub":
        db.log_event(uid, "sub", "cohort_start")
        import datetime as _dt
        _u = _dt.datetime.utcfromtimestamp(res["until"]).strftime("%d.%m.%Y")
        await update.message.reply_text(
            "⭐ Подписка ASTRO активна до " + _u + "!\n"
            "Открыты карта личности, расширенные прогнозы, соляр на год, "
            "личные вопросы по карте и мониторинг отношений 💞", reply_markup=main_menu())
        return
    if kind == "natal":
        await update.message.reply_text("✅ Полная карта открыта! Открой «Моя натальная карта».",
                                        reply_markup=main_menu())
        return
    if kind == "syn":
        pid = res.get("pid")
        kb = [[InlineKeyboardButton("💞 Открыть разбор", callback_data="syn_" + str(pid))]]
        await update.message.reply_text("✅ Разбор открыт!",
                                        reply_markup=InlineKeyboardMarkup(kb))


# ---------- еженедельный бесплатный дайджест ----------
async def _weekly_free_digest_push(ctx):
    """Персональный недельный дайджест для бесплатных пользователей — на дешёвом ИИ."""
    iso = datetime.date.today().isocalendar()
    week_key = str(iso[0]) + "-W" + str(iso[1])
    share_kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🌟 Открыть полную карту", callback_data="natal")],
        [InlineKeyboardButton("💞 Проверить совместимость", callback_data="syn_menu")],
        [InlineKeyboardButton("📤 Позвать друга", callback_data="invite")],
    ])
    for uid in db.weekly_free_digest_users(week_key, limit=500):
        try:
            b = db.user_birth(uid)
            if not b:
                continue
            chart = await build_chart_async(b)
            facts = engine.chart_facts(chart) + "\n\n" + extras.transit_facts(chart)
            digest = ""
            if ai.cheap_enabled():
                try:
                    digest = await ai.weekly_free_digest(facts)
                except Exception as e:
                    log.warning("weekly free AI failed for %s: %s", uid, e)
            if not digest:
                continue
            text = "🔮 Твой астро-дайджест недели\n\n" + digest
            await ctx.bot.send_message(uid, text, reply_markup=share_kb)
            db.mark_weekly_free_digest(uid, week_key)
            await asyncio.sleep(0.05)
        except Forbidden:
            db.mark_blocked(uid)
        except Exception as e:
            log.warning("weekly free digest failed for %s: %s", uid, e)


# ---------- ежедневная рассылка ----------
async def daily_job(ctx: ContextTypes.DEFAULT_TYPE):
    _now = datetime.datetime.now(datetime.timezone.utc)
    hour = _now.hour
    today = _now.date().isoformat()  # АУДИТ-ФИКС: дата в том же UTC, что и час
    # Авто-рассылка ПОСЛАНИЯ ДНЯ: первые 7 дней — всем (привычка), далее —
    # пригласившим друга или открывшим полный разбор натальной карты.
    # ВАЖНО: послание дня шлётся ТОЛЬКО дешёвой моделью (chat_cheap). Если
    # она не настроена/недоступна — НЕ шлём и НЕ помечаем отправку, а
    # догоняем юзеров на следующем часовом тике, когда модель встанет.
    if not ai.cheap_enabled():
        log.warning(
            "AI_CHEAP_KEY не настроен — послание дня сегодня НЕ рассылается. "
            "На дорогую модель НЕ откатываемся; задайте дешёвую модель, и "
            "рассылка догонит юзеров автоматически на следующем часовом тике.")
    else:
        # «Догон»: берём всех, чей час уже наступил (<= текущего) и кому
        # СЕГОДНЯ ещё не доставили. Если модель лежала в их час — отправим
        # сейчас, как только она поднялась.
        import datetime as _dt
        try:
            _yesterday = (_dt.date.fromisoformat(today) -
                          _dt.timedelta(days=1)).isoformat()
        except Exception:
            _yesterday = None
        sent = 0
        users_due = list(db.signday_auto_users_due(hour, DAILY_HOUR, today))
        sem = asyncio.Semaphore(int(os.getenv("DAILY_SEND_CONCURRENCY", "8") or "8"))

        async def _send_due_one(uid):
            nonlocal sent
            async with sem:
                try:
                    if db.get_signday_last(uid) == today:
                        return
                    sinfo = db.streak_info(uid)
                    if sinfo["last"] == today:
                        pcount, padv = sinfo["count"], False
                    elif _yesterday and sinfo["last"] == _yesterday:
                        pcount, padv = sinfo["count"] + 1, True
                    else:
                        pcount, padv = 1, True
                    head = "🌅 Твоё послание на сегодня:\n\n"
                    if padv and pcount >= 2:
                        _pl = _streak_progress_line(pcount)
                        head = ("🔥 " + str(pcount) + " дней подряд с тобой!\n" +
                                (_pl + "\n" if _pl else "") + head)
                    ok = await _send_day_message(ctx.bot, uid, header=head)
                    if ok:
                        db.set_signday_last(uid, today)
                        st = db.touch_streak(uid, today)
                        if st.get("milestone"):
                            gift = _grant_streak_reward(uid, st["milestone"])
                            if gift:
                                try:
                                    await ctx.bot.send_message(uid, gift)
                                except Exception:
                                    pass
                        sent += 1
                    await asyncio.sleep(0.05)
                except RetryAfter as e:
                    wait = getattr(e, "retry_after", 5)
                    log.warning("daily flood control: sleeping %ss", wait)
                    await asyncio.sleep(wait + 1)
                except Forbidden:
                    db.mark_blocked(uid)
                except Exception as e:
                    log.warning("daily send failed for %s: %s", uid, e)

        await asyncio.gather(*(_send_due_one(uid) for uid in users_due), return_exceptions=True)
        # ПРОВЕРКА ПОЛНОТЫ: сколько юзеров, чей час наступил, ещё без послания.
        # Если >0 — модель, видимо, недоступна: догоним на следующем часовом тике.
        pending = len(db.signday_auto_users_due(hour, DAILY_HOUR, today))
        if pending:
            log.warning(
                "Послание дня: в этот тик доставлено %d, ОСТАЛОСЬ %d без "
                "рассылки (дешёвая модель недоступна?). Догоним автоматически "
                "на следующем часовом тике.", sent, pending)
        else:
            log.info("Послание дня: доставлено %d, все назначенные на сегодня "
                     "юзеры получили рассылку.", sent)
    # Еженедельный гороскоп (полный доступ) — по понедельникам в DAILY_HOUR
    if hour == DAILY_HOUR and _now.date().weekday() == 0:
        await _weekly_push(ctx)
        await _weekly_free_digest_push(ctx)
    # Реактивационные пуши неактивным — раз в день в REACT_HOUR
    if hour == REACT_HOUR:
        await _react_push(ctx)
    # Мониторинг основного партнёра — ОТДЕЛЬНый час, НЕ вместе с посланием дня
    if hour == PARTNER_HOUR:
        await _partner_push(ctx)


async def cmd_daily_off(update, ctx):
    db.set_daily_optin(update.effective_user.id, False)
    await update.message.reply_text(
        "Ок, больше не буду присылать послание дня. /daily_on — включить.")


async def cmd_daily_on(update, ctx):
    uid = update.effective_user.id
    db.set_daily_optin(uid, True)
    if signday_unlocked(uid):
        await update.message.reply_text(
            "Готово! Буду присылать персональное послание дня каждое утро ✨")
    else:
        await update.message.reply_text(
            "Подписка включена. Чтобы послание дня приходило автоматически "
            "каждое утро, пригласи хотя бы одного друга — /invite 🎁")


async def cmd_stats(update, ctx):
    if update.effective_user.id != ADMIN_ID:
        return
    s = db.stats()
    def _fn(feat):
        f = db.funnel_counts(feat)
        return " → ".join(str(f[k]) for k in
                          ("view_paywall", "click_buy", "invoice_sent", "paid"))
    def _ret(feat):
        r7 = db.retention_report(feat, 7)
        r30 = db.retention_report(feat, 30)
        return ("D7 " + str(r7["pct"]) + "% (" + str(r7["retained"]) + "/" +
                str(r7["eligible"]) + "), D30 " + str(r30["pct"]) + "% (" +
                str(r30["retained"]) + "/" + str(r30["eligible"]) + ")")
    await update.message.reply_text(
        "📊 Статистика\n\n"
        "👤 Пользователей: " + str(s["users"]) + "\n"
        "⭐ Полный доступ куплен: " + str(s["pro"]) + "\n"
        "🎁 Пришли по рефералке: " + str(s["referrals"]) + "\n"
        "💳 Оплат: " + str(s["payments"]) + " на " + str(s["stars"]) + "⭐\n\n"
        "🪜 Воронка (👁 показ → 🛒 клик → 🧾 счёт → ✅ оплата):\n"
        "🌟 Натал: " + _fn("natal") + "\n"
        "💞 Совместимость: " + _fn("syn") + "\n"
        "⭐ Подписка: " + _fn("sub") + "\n\n"
        "📈 Удержание (активны на день N+ после старта):\n"
        "⭐ Подписка: " + _ret("sub") + "\n"
        "💞 Осн. партнёр: " + _ret("partner"))
    # АУДИТ-ФИКС 3.4: разрез по источникам трафика.
    try:
        srcs = db.source_breakdown()
    except Exception:
        srcs = []
    if srcs:
        _sl = ["", "📣 Источники (регистрации -> пейволл -> оплата):"]
        for row in srcs:
            _sl.append(
                "• " + str(row.get("source") or "(нет)") + ": " +
                str(row.get("users", 0)) + " -> " +
                str(row.get("view_paywall", 0)) + " -> " +
                str(row.get("paid", 0)))
        await update.message.reply_text("\n".join(_sl))


def menu_caption(uid):
    if is_admin(uid):
        return ("👑 Режим админа: все функции бесплатны.\n"
                "Выбери раздел 👇")
    return "✨ Что хочешь узнать сегодня? 👇"


async def cmd_menu(update, ctx):
    await update.message.reply_text(menu_caption(update.effective_user.id),
                                    reply_markup=main_menu())


async def menu_cb(update, ctx):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(menu_caption(q.from_user.id),
                               reply_markup=main_menu())


async def cmd_ai(update, ctx):
    if not is_admin(update.effective_user.id):
        return
    msg = await update.message.reply_text("🔌 Проверяю ИИ… ⏳")
    lines = [
        "🤖 СТАТУС ИИ",
        "",
        "Ключ: " + ("задан ✅" if ai.enabled() else "НЕ задан ❌"),
        "Провайдер: " + ai.provider_name(),
        "Модель: " + ai.AI_MODEL,
    ]
    ok, detail = await ai.selftest()
    lines.append("")
    lines.append(("✅ ИИ работает" if ok else "❌ ИИ недоступен") + "\n" + detail)
    lines.append("")
    if ok:
        lines.append("Значит, «🔮 Натальная карта» присылает живой разбор от ИИ.")
    else:
        lines.append("Сейчас бот отдаёт базовый (шаблонный) разбор. "
                     "Когда ИИ заработает — разбор станет в разы детальнее.")
    await msg.edit_text("\n".join(lines))


async def cmd_whoami(update, ctx):
    uid = update.effective_user.id
    role = "👑 Админ (всё бесплатно)" if is_admin(uid) else "Обычный пользователь"
    await update.message.reply_text(
        "Твой Telegram ID: " + str(uid) + "\nСтатус: " + role + "\n\n"
        "Если хочешь быть админом — впиши этот ID в ADMIN_ID в файле .env и перезапусти бота.")


async def _post_init(app):
    try:
        import concurrent.futures
        asyncio.get_running_loop().set_default_executor(
            concurrent.futures.ThreadPoolExecutor(max_workers=64))
    except Exception:
        pass
    """Показываем команды в меню Telegram (кнопка «/»)."""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
    except Exception:
        pass
    global BOT_USERNAME
    try:
        me = await app.bot.get_me()
        if me and me.username:
            BOT_USERNAME = me.username
            log.info("Bot username: @%s", BOT_USERNAME)
    except Exception:
        pass
    await app.bot.set_my_commands([
        BotCommand("start", "Меню / начать"),
        BotCommand("menu", "Открыть меню"),
        BotCommand("me", "Мой профиль"),
        BotCommand("invite", "Пригласить друзей"),
        BotCommand("top", "Рейтинг приглашений"),
        BotCommand("promo", "Активировать промокод"),
        BotCommand("settime", "Время послания дня"),
        BotCommand("help", "Что умеет бот"),
        BotCommand("glossary", "Словарь терминов"),
        BotCommand("signday", "Послание дня"),
        BotCommand("whoami", "Мой статус и ID"),
        BotCommand("daily_on", "Включить авто-послание дня"),
        BotCommand("daily_off", "Выключить авто-послание дня"),
    ])
    # Отдельное меню команд ТОЛЬКО для админа (видно только ему).
    try:
        from telegram import BotCommandScopeChat
        if ADMIN_ID:
            await app.bot.set_my_commands([
                BotCommand("health", "🩺 Здоровье бота"),
                BotCommand("broadcast", "📢 Рассылка всей базе"),
                BotCommand("user", "👤 Карточка юзера + платежи"),
                BotCommand("grant", "🎁 Выдать премиум/баланс"),
                BotCommand("refund", "↩️ Возврат по charge_id"),
                BotCommand("ban", "🔨 Забанить спамера"),
                BotCommand("unban", "✅ Разбанить"),
                BotCommand("resetuser", "♻️ Сброс состояния юзера"),
                BotCommand("backup", "💾 Бэкап сейчас"),
            ], scope=BotCommandScopeChat(chat_id=ADMIN_ID))
    except Exception as _e:
        log.warning("admin commands scope failed: %s", _e)
    log.info("Bot commands registered")


async def cmd_delete(update, ctx):
    """Удаление всех данных пользователя (приватность)."""
    uid = update.effective_user.id
    arg = (ctx.args[0].strip().lower() if ctx.args else "")
    if arg != "confirm":
        await update.message.reply_text(
            "🗑 Удаление данных\n\nЭто навсегда удалит твою карту рождения, "
            "сохранённых партнёров, покупки и бонусы. Отменить нельзя.\n\n"
            "Если уверен — отправь: /delete confirm")
        return
    db.delete_user(uid)
    await update.message.reply_text(
        "✅ Все твои данные удалены. Чтобы начать заново — /start.")


async def cmd_refund(update, ctx):
    """Админ: возврат Telegram Stars по charge_id."""
    if not is_admin(update.effective_user.id):
        return
    if not ctx.args:
        await update.message.reply_text("Использование: /refund <charge_id>")
        return
    charge = ctx.args[0].strip()
    pay = db.find_payment(charge)
    if not pay:
        await update.message.reply_text("Платёж не найден по этому charge_id.")
        return
    try:
        await ctx.bot.refund_star_payment(pay["user_id"], charge)
        await update.message.reply_text(
            "✅ Возврат " + str(pay["stars"]) + "⭐ выполнен (пользователь "
            + str(pay["user_id"]) + ").")
        try:
            await ctx.bot.send_message(
                pay["user_id"], "💫 Тебе вернули " + str(pay["stars"]) +
                "⭐ за покупку.")
        except Exception:
            pass
    except Exception as e:
        await update.message.reply_text("Не удалось вернуть: " + str(e))


# ===========================================================================
# АДМИН-КОМАНДЫ: рассылка, выдача премиума/баланса, бан, сброс FSM,
# поиск юзера/платежей, healthcheck, бэкапы.
# ===========================================================================
def _admin_uref(u):
    """Короткая подпись юзера для админских ответов."""
    if not u:
        return "?"
    uname = u.get("username")
    tag = ("@" + uname) if uname else (u.get("name") or "")
    return (str(u.get("user_id")) + (" (" + tag + ")" if tag else ""))


def _force_reset_state(app, uid):
    """Сброс застрявшего FSM ЛЮБОГО юзера (а не только вызвавшего).

    Чистим user_data и состояния обоих ConversationHandler'ов. Ключ состояния
    в личке = (chat_id, user_id) = (uid, uid)."""
    try:
        app.drop_user_data(uid)
    except Exception:
        pass
    for conv in (_ONBOARD_CONV, _PARTNER_CONV):
        if conv is None:
            continue
        try:
            convs = conv._conversations
            for key in list(convs.keys()):
                if isinstance(key, tuple) and uid in key:
                    convs.pop(key, None)
        except Exception:
            pass


def _last_backup_info():
    """(имя файла, возраст в часах) последнего снапшота или (None, None)."""
    try:
        files = sorted(f for f in os.listdir(BACKUP_DIR)
                       if f.startswith("astrobot-") and f.endswith(".db"))
    except Exception:
        return None, None
    if not files:
        return None, None
    last = files[-1]
    try:
        age_h = (time.time() - os.path.getmtime(
            os.path.join(BACKUP_DIR, last))) / 3600.0
    except Exception:
        age_h = None
    return last, age_h


async def cmd_broadcast(update, ctx):
    """/broadcast <текст> или reply на сообщение — рассылка всей базе."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    msg = update.message
    reply = msg.reply_to_message if msg else None
    text = " ".join(ctx.args) if ctx.args else ""
    if not text and not reply:
        await msg.reply_text(
            "Рассылка: /broadcast <текст> или ответьте этой командой "
            "на сообщение (тогда уйдёт копия с картинками).")
        return
    targets = db.broadcast_targets()
    total = len(targets)
    await msg.reply_text("Стартую рассылку на " + str(total) + " пользователей…")
    sent = 0
    failed = 0
    blocked = 0
    for tid in targets:
        try:
            if reply is not None:
                await ctx.bot.copy_message(
                    chat_id=tid, from_chat_id=reply.chat_id,
                    message_id=reply.message_id)
            else:
                await ctx.bot.send_message(tid, text)
            sent += 1
        except RetryAfter as e:
            await asyncio.sleep(float(getattr(e, "retry_after", 3)) + 0.5)
            try:
                if reply is not None:
                    await ctx.bot.copy_message(
                        chat_id=tid, from_chat_id=reply.chat_id,
                        message_id=reply.message_id)
                else:
                    await ctx.bot.send_message(tid, text)
                sent += 1
            except Exception:
                failed += 1
        except Forbidden:
            blocked += 1
            try:
                db.mark_blocked(tid)
            except Exception:
                pass
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)  # ~20 сообщ./сек — в пределах лимитов Telegram
    await ctx.bot.send_message(
        uid, "✅ Рассылка завершена\nДоставлено: " + str(sent) +
        "\nЗаблокировали бота: " + str(blocked) +
        "\nОшибки: " + str(failed) + " / всего " + str(total))


async def cmd_grant(update, ctx):
    """/grant <uid|@user> sub <дней> | pro | natal | balance <₽> | credits <n>
    Ручная компенсация конкретному пострадавшему юзеру."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    args = ctx.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Формат: /grant <uid|@user> sub <дней> | pro | natal | "
            "balance <₽> | credits <n>")
        return
    target = db.find_user(args[0])
    if not target:
        await update.message.reply_text("Юзер не найден: " + args[0])
        return
    tid = target["user_id"]
    kind = args[1].lower()
    note_user = ""
    try:
        if kind == "sub":
            days = int(args[2]) if len(args) > 2 else SUB_DAYS
            db.grant_sub(tid, days)
            done = "подписка на " + str(days) + " дн."
            note_user = "✨ Вам выдана подписка на " + str(days) + " дней!"
        elif kind == "pro":
            db.grant_pro(tid)
            done = "полный доступ (натальная карта)"
            note_user = "✨ Вам открыт полный разбор натальной карты!"
        elif kind == "natal":
            if not db.has_unlock(tid, "natal", "self"):
                db.add_unlock(tid, "natal", "self")
            done = "разбор натальной карты"
            note_user = "✨ Вам открыт разбор натальной карты!"
        elif kind == "balance":
            rub = int(args[2]) if len(args) > 2 else 0
            db.add_balance(tid, rub, kind="admin_grant", note="компенсация")
            done = "баланс +" + str(rub) + "₽"
            note_user = "💰 Вам начислено " + str(rub) + "₽ на баланс."
        elif kind == "credits":
            n = int(args[2]) if len(args) > 2 else 1
            db.add_referral_credit(tid, n)
            done = "реферальные кредиты +" + str(n)
            note_user = "🎁 Вам начислено бонусов: " + str(n)
        else:
            await update.message.reply_text("Неизвестный тип: " + kind)
            return
    except Exception as e:
        await update.message.reply_text("Ошибка: " + str(e))
        return
    await update.message.reply_text(
        "✅ Выдано " + _admin_uref(target) + ": " + done)
    if note_user:
        try:
            await ctx.bot.send_message(tid, note_user)
        except Exception:
            pass


async def cmd_ban(update, ctx):
    """/ban <uid|@user> — забанить спамера (все апдейты игнорируются)."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    if not ctx.args:
        await update.message.reply_text("Формат: /ban <uid|@user>")
        return
    target = db.find_user(ctx.args[0])
    if not target:
        await update.message.reply_text("Юзер не найден: " + ctx.args[0])
        return
    db.set_banned(target["user_id"], True)
    await update.message.reply_text("🔨 Забанен: " + _admin_uref(target))


async def cmd_unban(update, ctx):
    """/unban <uid|@user> — снять бан."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    if not ctx.args:
        await update.message.reply_text("Формат: /unban <uid|@user>")
        return
    target = db.find_user(ctx.args[0])
    if not target:
        await update.message.reply_text("Юзер не найден: " + ctx.args[0])
        return
    db.set_banned(target["user_id"], False)
    await update.message.reply_text("✅ Разбанен: " + _admin_uref(target))


async def cmd_resetuser(update, ctx):
    """/resetuser <uid|@user> — сбросить застрявшее состояние чужого юзера."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    if not ctx.args:
        await update.message.reply_text("Формат: /resetuser <uid|@user>")
        return
    target = db.find_user(ctx.args[0])
    if not target:
        await update.message.reply_text("Юзер не найден: " + ctx.args[0])
        return
    tid = target["user_id"]
    _force_reset_state(ctx.application, tid)
    await update.message.reply_text("♻️ Состояние сброшено: " + _admin_uref(target))
    try:
        await ctx.bot.send_message(
            tid, "Состояние сброшено. Начните заново — /start")
    except Exception:
        pass


async def cmd_userinfo(update, ctx):
    """/user <uid|@user> — профиль + последние платежи с charge_id для /refund."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    if not ctx.args:
        await update.message.reply_text("Формат: /user <uid|@user>")
        return
    target = db.find_user(ctx.args[0])
    if not target:
        await update.message.reply_text("Юзер не найден: " + ctx.args[0])
        return
    tid = target["user_id"]
    lines = ["👤 " + _admin_uref(target)]
    try:
        lines.append("Подписка: " + ("да" if db.is_sub(tid) else "нет"))
        lines.append("Полный доступ (натал): " +
                     ("да" if db.has_unlock(tid, "natal", "self") else "нет"))
        lines.append("Баланс: " + str(db.get_balance(tid)) + "₽")
        lines.append("Забанен: " + ("да" if db.is_banned(tid) else "нет"))
    except Exception:
        pass
    pays = db.payments_of(tid, limit=10)
    if pays:
        lines.append("\n💳 Последние платежи (скопируй строку для возврата):")
        for p in pays:
            ts = time.strftime("%Y-%m-%d %H:%M",
                               time.gmtime(p.get("created_at") or 0))
            lines.append("• " + ts + " — " + str(p.get("kind")) + " — " +
                         str(p.get("stars")) + "⭐")
            lines.append("/refund " + str(p.get("charge_id")))
    else:
        lines.append("\nПлатежей нет.")
    await update.message.reply_text("\n".join(lines))


async def cmd_health(update, ctx):
    """/health — аптайм, целостность БД, метрики ИИ, возраст бэкапа."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    up = int(time.time() - START_TS)
    up_h = up // 3600
    up_m = (up % 3600) // 60
    lines = ["🩺 Здоровье бота v" + str(VERSION)]
    lines.append("Аптайм: " + str(up_h) + "ч " + str(up_m) + "м")
    try:
        chk = db.integrity_check()
    except Exception as e:
        chk = "error: " + str(e)
    lines.append("Целостность БД: " + str(chk))
    try:
        sz = os.path.getsize(db.db_path()) / (1024.0 * 1024.0)
        lines.append("Размер БД: " + ("%.1f" % sz) + " MB")
    except Exception:
        pass
    try:
        st = ai.stats()
        lines.append("ИИ: вызовов " + str(st["calls"]) + ", ошибок " +
                     str(st["fail"]) + " (" + str(st["fail_pct"]) + "%), "
                     "ср. " + str(st["avg_ms"]) + " мс")
        if st.get("last_error"):
            ets = time.strftime("%m-%d %H:%M",
                                time.gmtime(st.get("last_error_ts") or 0))
            lines.append("Посл. ошибка ИИ (" + ets + "): " +
                         str(st["last_error"])[:180])
    except Exception:
        pass
    try:
        alive, _ = await ai.selftest()  # АУДИТ-ФИКС 1.7: selftest возвращает кортеж
        lines.append("ИИ сейчас: " + ("✅ ok" if alive else "⚠️ нет ответа"))
    except Exception:
        pass
    last, age_h = _last_backup_info()
    if last:
        lines.append("Посл. бэкап: " + last +
                     ((" (" + ("%.1f" % age_h) + "ч назад)") if age_h is not None else ""))
    else:
        lines.append("Посл. бэкап: нет (ещё не создавался)")
    await update.message.reply_text("\n".join(lines))


async def cmd_backup(update, ctx):
    """/backup — сделать снапшот ПРЯМО СЕЙЧАС и прислать файл админу."""
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    await update.message.reply_text("Делаю бэкап…")
    try:
        path = db.backup_now(BACKUP_DIR)
        db.rotate_backups(BACKUP_DIR)
    except Exception as e:
        await update.message.reply_text("❌ Бэкап не удался: " + str(e))
        return
    try:
        with open(path, "rb") as f:
            await ctx.bot.send_document(
                uid, document=f, filename=os.path.basename(path),
                caption="✅ Снапшот БД (integrity_check: ok)")
    except Exception as e:
        await update.message.reply_text(
            "Бэкап создан (" + path + "), но не удалось отправить файл: " + str(e))


async def _backup_job(ctx):
    """Автобэкап по расписанию: снапшот + ротация, раз в сутки — копия админу."""
    try:
        path = db.backup_now(BACKUP_DIR)
        db.rotate_backups(BACKUP_DIR)
        log.info("backup ok: %s", path)
    except Exception as e:
        log.error("backup FAILED: %s", e)
        if ADMIN_ID:
            try:
                await ctx.bot.send_message(
                    ADMIN_ID, "🚨 Автобэкап НЕ удался: " + str(e))
            except Exception:
                pass
        return
    try:
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if ADMIN_ID and ctx.bot_data.get("backup_offsite_day") != today:
            ctx.bot_data["backup_offsite_day"] = today
            with open(path, "rb") as f:
                await ctx.bot.send_document(
                    ADMIN_ID, document=f, filename=os.path.basename(path),
                    caption="💾 Суточный offsite-бэкап")
    except Exception as e:
        log.error("offsite backup send failed: %s", e)


async def on_error(update, ctx):
    log.exception("Ошибка при обработке update: %s", ctx.error)
    # АЛЕРТИНГ АДМИНУ (с троттлингом): узнаём о падении сразу, а не из жалоб.
    global _LAST_ALERT_TS
    try:
        now = time.time()
        if ADMIN_ID and (now - _LAST_ALERT_TS) >= _ALERT_MIN_INTERVAL:
            _LAST_ALERT_TS = now
            tb = "".join(traceback.format_exception(
                type(ctx.error), ctx.error,
                getattr(ctx.error, "__traceback__", None)))[-1200:]
            uid = None
            if isinstance(update, Update) and update.effective_user:
                uid = update.effective_user.id
            await ctx.bot.send_message(
                ADMIN_ID, "🚨 Ошибка в боте\nuid: " + str(uid) + "\n\n" + tb)
    except Exception:
        pass
    try:
        if isinstance(update, Update):
            tgt = None
            if update.callback_query:
                tgt = update.callback_query.message
            elif update.effective_message:
                tgt = update.effective_message
            if tgt:
                await tgt.reply_text(
                    "⚠️ Упс, что-то пошло не так. Попробуй ещё раз через минуту "
                    "или нажми /menu.")
    except Exception:
        pass


# ---------- баланс и пополнение (1⭐ = 1₽) ----------
async def show_balance(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    bal = db.get_balance(uid)
    earned = db.ref_earned(uid)
    txt = ("💎 Баланс: " + str(bal) + "₽\n"
           "1⭐ = 1₽ — пополняй звёздами и трать на любые разборы.\n\n"
           "🤝 Заработано с друзей: " + str(earned) + "₽\n"
           "Получай " + str(db.REF_CASHBACK_PERCENT) +
           "% с каждого пополнения тех, кого пригласил!")
    kb = [[InlineKeyboardButton("💎 Пополнить баланс", callback_data="topup")],
          [InlineKeyboardButton("🎁 Пригласить друзей", callback_data="invite")],
          [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
    await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb))


async def show_topup(update, ctx):
    q = update.callback_query
    await q.answer()
    kb = [[InlineKeyboardButton(str(n) + "⭐ → " + str(n) + "₽",
                                callback_data="topup_" + str(n))]
          for n in TOPUP_PACKS]
    kb.append([InlineKeyboardButton("⬅️ Назад", callback_data="balance")])
    await q.message.reply_text(
        "💎 Пополнение баланса\n\n"
        "1⭐ = 1₽. Звёзды зачисляются на баланс, тратить можно на любые "
        "разборы. Выбери сумму 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def buy_topup(update, ctx):
    q = update.callback_query
    await q.answer()
    try:
        n = int(q.data.split("_")[1])
    except Exception:
        n = TOPUP_PACKS[0]
    await _safe_invoice(q, ctx,
                        "Пополнение баланса на " + str(n) + "₽",
                        "Зачислим " + str(n) + "₽ на твой баланс (1⭐ = 1₽)",
                        "topup_" + str(n), n)


async def _do_paybal(q, uid, kind, ref, price, note, ok_text, ok_kb):
    """АУДИТ-ФИКС: атомарная покупка + гашение кнопки, чтобы 10 кликов
    не списали деньги N раз. Вся проверка+списание+выдача — в ОДНОЙ транзакции БД."""
    # гасим инлайн-кнопку сразу — повторные клики по той же кнопке не сработают
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    res = db.purchase_unlock(uid, kind, ref, price, note)
    if res.get("ok"):
        await q.message.reply_text(
            ok_text + "\nОстаток: " + str(res.get("balance", 0)) + "₽",
            reply_markup=ok_kb)
        return
    if res.get("reason") == "already":
        await q.message.reply_text(
            "Уже открыто ✅", reply_markup=ok_kb)
        return
    bal = res.get("balance", db.get_balance(uid))
    kb = [[InlineKeyboardButton("💎 Пополнить баланс", callback_data="topup")]]
    await q.message.reply_text(
        "Недостаточно средств на балансе (" + str(bal) +
        "₽ из " + str(price) + "₽). Пополни баланс 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def paybal_natal(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if has_full(uid):
        await q.message.reply_text(
            "Полная карта уже открыта ✅",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🌟 Открыть карту", callback_data="natal")],
                 [InlineKeyboardButton("⬅️ Меню", callback_data="menu")]]))
        return
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🌟 Открыть карту", callback_data="natal")]])
    await _do_paybal(q, uid, "natal", "self", PRICE_NATAL, "natal self",
                     "✅ Полная карта открыта (с баланса)!", kb)


async def paybal_syn(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    pid = q.data.split("_")[2]
    # АУДИТ-ФИКС 1.6: партнёр должен принадлежать юзеру.
    if not _owned_partner(uid, pid):
        await q.message.reply_text("Не нашёл этого человека 🤷")
        return
    kb_open = InlineKeyboardMarkup(
        [[InlineKeyboardButton("💞 Открыть разбор", callback_data="syn_" + pid)],
         [InlineKeyboardButton("⬅️ Мои люди", callback_data="syn_menu")]])
    # АУДИТ-ФИКС 1.5: проверяем unlock КОНКРЕТНОЙ синастрии, а не натала.
    if db.has_unlock(uid, "syn", str(pid)):
        await q.message.reply_text("Этот разбор уже открыт ✅", reply_markup=kb_open)
        return
    await _do_paybal(q, uid, "syn", pid, PRICE_SYNASTRY, "syn " + pid,
                     "✅ Разбор открыт (с баланса)!", kb_open)


# ---------- соляр (Solar Return) ----------
@single_flight
async def show_solar(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    birth = db.user_birth(uid)
    if not birth:
        await q.message.reply_text("Заполним данные рождения 👇", reply_markup=_need_birth_kb())
        return
    try:
        dt, schart = await asyncio.to_thread(
            engine.solar_return_chart, birth, None)
    except Exception as e:
        log.warning("solar failed: %s", e)
        await q.message.reply_text("Не удалось рассчитать соляр, попробуй позже.")
        return
    year = dt.year
    myname = (db.get_user(uid) or {}).get("name") or ""
    if media.available():
        try:
            _sub = (myname + " · " if myname else "") + dt.strftime("%d.%m.%Y")
            wheel = await asyncio.to_thread(media.chart_wheel_png, schart,
                                            "Соляр " + str(year), _sub)
            await _send_card(
                q.message, wheel, "☀️ Соляр " + str(year) + " — карта года",
                kb=_share_card_kb("Смотрю свой астро-год по соляру ☀️ А ты?"),
                ctx=ctx, share_text="Мой астро-год по соляру ☀️")
        except Exception:
            pass
    if not has_sub(uid):
        kb = [[InlineKeyboardButton("⭐ Открыть в подписке ASTRO", callback_data="astro")],
              [InlineKeyboardButton("⬅️ Прогнозы", callback_data="forecasts")]]
        await q.message.reply_text(
            texts.SOLAR_PAYWALL.format(year=year, date=dt.strftime("%d.%m.%Y")),
            reply_markup=InlineKeyboardMarkup(kb))
        return
    back = [[InlineKeyboardButton("⬅️ Прогнозы", callback_data="forecasts")]]
    if ai.enabled():
        _ph, _sp = await _spin(q.message, "Считаю твой год по соляру")
        secs = await ai.solar_reading(engine.solar_facts(schart, dt, year))
        await _done(_ph, _sp)
        if secs:
            for i, c in enumerate(secs):
                last = (i == len(secs) - 1)
                await q.message.reply_text(
                    c, reply_markup=InlineKeyboardMarkup(back) if last else None)
                await asyncio.sleep(0.3)
            return
        await q.message.reply_text(
            "⚠️ Звёзды сейчас перегружены и не собрали разбор соляра — "
            "попробуй ещё раз через пару минут 🙏",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔁 Повторить", callback_data="solar")]] + back))
        return
    await q.message.reply_text(
        "⚠️ Разбор соляра временно недоступен. "
        "Попробуй позже 🙏", reply_markup=InlineKeyboardMarkup(back))


# ---------- реактивация и еженедельный пуш ----------
async def _track_active(update, ctx):
    """Любое действие пользователя — обновляем активность (group=-1).
    Забаненного админом спамера отсекаем СРАЗУ (ApplicationHandlerStop —
    дальше ни один хендлер не отработает)."""
    uid = update.effective_user.id if update.effective_user else None
    if uid is not None:
        try:
            if db.is_banned(uid):
                raise ApplicationHandlerStop
        except ApplicationHandlerStop:
            raise
        except Exception:
            pass
    try:
        if uid is not None:
            db.touch_active(uid)
    except Exception:
        pass


REACT_MSGS = {
    1: ("🌙 Звёзды соскучились по тебе!\n\n"
        "Твоё персональное «Послание дня» уже готово — загляни и узнай, "
        "что говорит небо именно тебе сегодня 👇"),
    2: ("✨ Прошло несколько дней — а небо изменилось!\n\n"
        "Транзиты сместились, и твой прогноз стал другим. "
        "Проверь, что сейчас важно именно для тебя 🔮"),
    3: ("💫 Мы скучаем! Лови повод вернуться:\n\n"
        "Загляни в бота — тебя ждёт свежее послание дня, "
        "обновлённый прогноз и совместимость с близкими 💞"),
}


async def _react_push(ctx):
    """Реактивация неактивных: этапы 7 / 3 / 1 дней."""
    plan = [(3, 7), (2, 3), (1, 1)]  # (этап, дней неактивности)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔮 Открыть бота", callback_data="menu")]])
    for stage, days in plan:
        for uid in db.inactive_users(days, stage):
            try:
                await ctx.bot.send_message(uid, REACT_MSGS[stage],
                                           reply_markup=kb)
                db.set_react_stage(uid, stage)
                await asyncio.sleep(0.05)
            except RetryAfter as e:
                wait = getattr(e, "retry_after", 5)
                log.warning("react flood control: sleeping %ss", wait)
                await asyncio.sleep(wait + 1)
            except Forbidden:
                db.mark_blocked(uid)  # АУДИТ-ФИКС 1.8: бот заблокирован — помечаем
                db.set_react_stage(uid, stage)
            except Exception as e:
                log.warning("react push failed for %s: %s", uid, e)


async def _weekly_push(ctx):
    """Понедельник: персональный гороскоп на неделю — тем, кто открыл полный доступ."""
    iso = datetime.date.today().isocalendar()
    week_key = str(iso[0]) + "-W" + str(iso[1])
    for uid in db.weekly_users(week_key):
        try:
            birth = db.user_birth(uid)
            if not birth:
                continue
            chart = await build_chart_async(birth)
            secs = None
            if ai.enabled():
                secs = await ai.week_reading(engine.chart_facts(chart))
            if not secs:
                continue
            await ctx.bot.send_message(
                uid, "📅 Твой персональный гороскоп на неделю 👇")
            for c in secs:
                await ctx.bot.send_message(uid, c)
                await asyncio.sleep(0.05)
            db.set_week_last(uid, week_key)
            await asyncio.sleep(0.05)
        except Forbidden:
            db.mark_blocked(uid)
        except Exception as e:
            log.warning("weekly push failed for %s: %s", uid, e)


# ===========================================================================
# Подписка ASTRO, оплата бонусами, основной партнёр и ежедневный
# мониторинг отношений.
# ===========================================================================
async def show_astro(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if has_sub(uid):
        import datetime as _dt
        _u = _dt.datetime.utcfromtimestamp(db.sub_until_ts(uid)).strftime("%d.%m.%Y")
        kb = [[InlineKeyboardButton("✨ Послание дня", callback_data="signday")],
              [InlineKeyboardButton("🔎 Уточнения по карте", callback_data="ask")],
              [InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")]]
        await q.message.reply_text(
            "⭐ Подписка ASTRO активна до " + _u + ".\n\n"
            "Тебе открыто всё: расширенные прогнозы, соляр на год, личные вопросы "
            "по карте и мониторинг отношений 💞", reply_markup=InlineKeyboardMarkup(kb))
        return
    db.log_event(uid, "sub", "view_paywall")  # АУДИТ-ФИКС 3.4: лог показа пейволла
    text = texts.ASTRO_SUB.format(q=ASTRO_Q_PER_DAY, price=PRICE_SUB, days=SUB_DAYS)
    kb = [[InlineKeyboardButton("⭐ Оформить за " + str(PRICE_SUB) + "⭐",
                                callback_data="buy_sub")]]
    if db.get_balance(uid) >= PRICE_SUB:
        kb.append([InlineKeyboardButton(
            "💎 Оформить с баланса (" + str(PRICE_SUB) + "₽)",
            callback_data="paybal_sub")])
    kb.append([InlineKeyboardButton("⬅️ Главное меню", callback_data="menu")])
    await q.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb))


async def buy_sub(update, ctx):
    q = update.callback_query
    await q.answer()
    await _safe_invoice(q, ctx,
                        "Подписка ASTRO на " + str(SUB_DAYS) + " дней",
                        "Расширенные прогнозы, соляр на год, вопросы по карте и мониторинг пары",
                        "sub_" + str(SUB_DAYS), PRICE_SUB)


async def paybal_sub(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    res = db.buy_sub_balance(uid, PRICE_SUB, SUB_DAYS)
    if res.get("ok"):
        db.log_event(uid, "sub", "cohort_start")
        import datetime as _dt
        _u = _dt.datetime.utcfromtimestamp(res["until"]).strftime("%d.%m.%Y")
        await q.message.reply_text(
            "⭐ Подписка ASTRO активна до " + _u + "! Остаток: " +
            str(res.get("balance", 0)) + "₽", reply_markup=main_menu())
        return
    bal = res.get("balance", db.get_balance(uid))
    kb = [[InlineKeyboardButton("💎 Пополнить баланс", callback_data="topup")]]
    await q.message.reply_text(
        "На балансе " + str(bal) + "₽ из " + str(PRICE_SUB) + "₽. Пополни 👇",
        reply_markup=InlineKeyboardMarkup(kb))


async def cred_natal(update, ctx):
    q = update.callback_query
    await q.answer()
    try:  # АУДИТ-ФИКС 1.12: гасим кнопку сразу — нет двойных кликов
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    uid = q.from_user.id
    res = db.spend_credits_for_unlock(uid, "natal", "self", CREDITS_NATAL)
    if res.get("ok"):
        await q.message.reply_text(
            "🎟️ Открыл полную карту за бонусы! Открой «🌟 Натальная карта».",
            reply_markup=main_menu())
        return
    if res.get("reason") == "already":
        await q.message.reply_text("Это уже открыто 😉", reply_markup=main_menu())
        return
    await q.message.reply_text(
        "Бонусов пока не хватает (нужно " + str(CREDITS_NATAL) +
        "). Приглашай друзей — и открой бесплатно!", reply_markup=main_menu())


async def cred_syn(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    pid = q.data.split("_")[1]
    if not _owned_partner(uid, pid):  # АУДИТ-ФИКС 1.6
        await q.message.reply_text("Не нашёл этого человека 🤷")
        return
    try:  # АУДИТ-ФИКС 1.12: гасим кнопку сразу
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    res = db.spend_credits_for_unlock(uid, "syn", pid, CREDITS_SYN)
    if res.get("ok"):
        kb = [[InlineKeyboardButton("💞 Открыть разбор", callback_data="syn_" + str(pid))]]
        await q.message.reply_text(
            "🎟️ Открыл разбор пары за бонусы!",
            reply_markup=InlineKeyboardMarkup(kb))
        return
    if res.get("reason") == "already":
        kb = [[InlineKeyboardButton("💞 Открыть разбор", callback_data="syn_" + str(pid))]]
        await q.message.reply_text("Это уже открыто 😉",
                                   reply_markup=InlineKeyboardMarkup(kb))
        return
    await q.message.reply_text(
        "Бонусов пока не хватает (нужно " + str(CREDITS_SYN) +
        "). Приглашай друзей — и открой бесплатно!", reply_markup=main_menu())


async def set_main_partner_cb(update, ctx):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    pid = int(q.data.split("_")[1])
    p = _owned_partner(uid, pid)  # АУДИТ-ФИКС 1.6
    if not p:
        await q.message.reply_text("Не нашёл этого человека 🤷")
        return
    db.set_main_partner(uid, pid)
    db.log_event(uid, "partner", "cohort_start")
    sub = has_sub(uid)
    extra = ("Каждый день буду присылать прогноз по вашим отношениям 💞"
             if sub else
             "Раз в день пришлю короткую подсказку по вашим отношениям. "
             "А с ⭐ ASTRO — это будут полноценные советы: что делать, чего "
             "избегать и какой день вас ждёт.")
    kb = [[InlineKeyboardButton("⭐ Подписка ASTRO", callback_data="astro")],
          [InlineKeyboardButton("👥 Мои люди", callback_data="syn_menu")]]
    await q.message.reply_text(
        "💞 " + (p.get("name") or "Партнёр") + " теперь твой основной человек.\n\n"
        + extra, reply_markup=InlineKeyboardMarkup(kb))


async def _partner_push(ctx):
    """Прогноз по основному партнёру — ОТДЕЛЬНО от послания дня (вовлечённость)."""
    today = datetime.date.today().isoformat()
    sent = 0
    for uid, pid in db.partner_push_users(today):
        try:
            b1 = db.user_birth(uid)
            p = db.get_partner(pid)
            if not b1 or not p:
                continue
            pbirth = db.partner_birth(p)
            sub = db.is_sub(uid)
            A = await build_chart_async(b1)
            Bc = await build_chart_async(pbirth)
            syn = await synastry_async(A, Bc)
            facts = ("Партнёр: " + (p.get("name") or "") + "\n"
                     "Общая совместимость пары: " + str(syn.get("overall")) + "%\n\n"
                     + engine.synastry_aspects_facts(syn, "Ты", p.get("name") or "партнёр")
                     + "\n\n" + extras.transit_facts(A))
            text = await ai.partner_day(facts, p.get("name") or "партнёр", extended=sub)
            if not text:
                continue
            head = "💞 " + (p.get("name") or "Ваши отношения") + " сегодня\n\n"
            await ctx.bot.send_message(uid, head + text)
            db.set_partner_last(uid, today)
            sent += 1
            await asyncio.sleep(0.05)
        except Forbidden:
            db.mark_blocked(uid)
        except Exception as e:
            log.warning("partner push failed for %s: %s", uid, e)
    if sent:
        log.info("Мониторинг пары: отправлено %d", sent)


def build_app():
    db.set_path(DB_PATH)
    db.init()
    _b = Application.builder().token(TOKEN).post_init(_post_init)
    _b = _b.concurrent_updates(256)
    try:
        from telegram.ext import AIORateLimiter
        _b = _b.rate_limiter(AIORateLimiter(max_retries=3))
    except Exception as _e:
        logging.getLogger("bot").warning("AIORateLimiter off: %s", _e)
    app = _b.build()

    onboard = ConversationHandler(
        entry_points=[CommandHandler("start", start),
                      CommandHandler("edit", edit_birth_start),
                      CallbackQueryHandler(edit_birth_start, pattern="^editbirth$")],
        states={
            B_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, b_date),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            B_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, b_time),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            B_CITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, b_city),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            B_OFFSET: [MessageHandler(filters.TEXT & ~filters.COMMAND, b_offset),
                       CallbackQueryHandler(b_offset_preset, pattern=r"^tzpreset_"),
                       MessageHandler(_NON_TEXT, _reprompt_non_text)],
        },
        fallbacks=[CommandHandler("cancel", cancel),
                   CommandHandler("menu", cancel_menu),
                   MessageHandler(filters.COMMAND, cancel_menu)],
        allow_reentry=True,
    )
    partner_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(
            add_partner_start,
            pattern=r"^addp_(love|marriage|family|friend|work)$")],
        states={
            P_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, p_name),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            P_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, p_date),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            P_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, p_time),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            P_CITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, p_city),
                     MessageHandler(_NON_TEXT, _reprompt_non_text)],
            P_OFFSET: [MessageHandler(filters.TEXT & ~filters.COMMAND, p_offset),
                       CallbackQueryHandler(p_offset_preset, pattern=r"^ptzpreset_"),
                       MessageHandler(_NON_TEXT, _reprompt_non_text)],
        },
        fallbacks=[CommandHandler("cancel", cancel),
                   # АУДИТ-ФИКС UX 2.7: /start в партнёрском диалоге возвращал
                   # B_DATE (нет в states) — диалог зависал. Теперь корректный выход.
                   CommandHandler("start", cancel_menu),
                   CommandHandler("menu", cancel_menu),
                   MessageHandler(filters.COMMAND, cancel_menu)],
        allow_reentry=True,
    )
    # Сохраняем ссылки на conversation-хендлеры, чтобы /resetuser мог
    # сбросить застрявшее состояние чужого юзера.
    global _ONBOARD_CONV, _PARTNER_CONV
    _ONBOARD_CONV = onboard
    _PARTNER_CONV = partner_conv
    app.add_handler(onboard)
    app.add_handler(partner_conv)
    # Админ-команды (внутри каждой есть проверка is_admin).
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("grant", cmd_grant))
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("resetuser", cmd_resetuser))
    app.add_handler(CommandHandler("user", cmd_userinfo))
    app.add_handler(CommandHandler("health", cmd_health))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CallbackQueryHandler(ask_start, pattern="^ask$"))
    app.add_handler(CallbackQueryHandler(ask_human, pattern="^askme$"))
    app.add_handler(TypeHandler(Update, _track_active), group=-1)
    app.add_handler(CommandHandler("menu", cmd_menu))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("me", cmd_me))
    app.add_handler(CommandHandler("invite", cmd_invite))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("promo", cmd_promo))
    app.add_handler(CommandHandler("newpromo", cmd_newpromo))
    app.add_handler(CommandHandler("settime", cmd_settime))
    app.add_handler(CommandHandler("signday", show_signday))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("delete", cmd_delete))
    app.add_handler(CommandHandler("refund", cmd_refund))
    app.add_handler(CommandHandler("ai", cmd_ai))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("daily_off", cmd_daily_off))
    app.add_handler(CommandHandler("daily_on", cmd_daily_on))
    app.add_handler(CallbackQueryHandler(show_natal, pattern="^natal$"))
    app.add_handler(CallbackQueryHandler(natal_more, pattern="^natal_more$"))
    app.add_handler(CallbackQueryHandler(
        natal_section, pattern=r"^nsec_(love|career|mind|soul|karma)$"))
    app.add_handler(CommandHandler("glossary", show_glossary))
    app.add_handler(CallbackQueryHandler(show_glossary, pattern="^glossary$"))
    app.add_handler(CallbackQueryHandler(syn_menu, pattern="^syn_menu$"))
    app.add_handler(CallbackQueryHandler(run_synastry, pattern=r"^syn_\d+$"))
    app.add_handler(CallbackQueryHandler(show_compat_link, pattern="^compat_link$"))
    app.add_handler(CallbackQueryHandler(show_my_compat_top, pattern="^compat_top$"))
    app.add_handler(CallbackQueryHandler(run_user_compat, pattern=r"^runcompat_\d+$"))
    app.add_handler(CallbackQueryHandler(show_week, pattern="^week$"))
    app.add_handler(CallbackQueryHandler(show_transit, pattern="^transit$"))
    app.add_handler(CallbackQueryHandler(show_moon, pattern="^moon$"))
    app.add_handler(CallbackQueryHandler(show_retro, pattern="^retro$"))
    app.add_handler(CallbackQueryHandler(show_numerology, pattern="^numerology$"))
    app.add_handler(CallbackQueryHandler(zsign_start, pattern="^zsign$"))
    app.add_handler(CallbackQueryHandler(zsign_a, pattern=r"^za_\d+$"))
    app.add_handler(CallbackQueryHandler(zsign_b, pattern=r"^zb_\d+_\d+$"))
    app.add_handler(CallbackQueryHandler(show_invite, pattern="^invite$"))
    app.add_handler(CallbackQueryHandler(show_top, pattern="^top$"))
    app.add_handler(CallbackQueryHandler(show_profile, pattern="^profile$"))
    app.add_handler(CallbackQueryHandler(menu_cb, pattern="^menu$"))
    app.add_handler(CallbackQueryHandler(show_dignities, pattern="^dignities$"))
    app.add_handler(CallbackQueryHandler(show_wheel, pattern="^wheel$"))
    app.add_handler(CallbackQueryHandler(send_natal_pdf, pattern="^natal_pdf$"))
    app.add_handler(CallbackQueryHandler(show_signday, pattern="^signday$"))
    app.add_handler(CallbackQueryHandler(show_forecasts, pattern="^forecasts$"))
    app.add_handler(CallbackQueryHandler(show_tools, pattern="^tools$"))
    app.add_handler(CallbackQueryHandler(sphere_menu, pattern="^sphere$"))
    app.add_handler(CallbackQueryHandler(show_sphere, pattern=r"^sph_(love|money|work|health)$"))
    app.add_handler(CallbackQueryHandler(buy_natal, pattern="^buy_natal$"))
    app.add_handler(CallbackQueryHandler(buy_syn, pattern=r"^buysyn_\d+$"))
    app.add_handler(CallbackQueryHandler(add_partner_menu, pattern="^add_partner$"))
    app.add_handler(CallbackQueryHandler(show_balance, pattern="^balance$"))
    app.add_handler(CallbackQueryHandler(show_topup, pattern="^topup$"))
    app.add_handler(CallbackQueryHandler(buy_topup, pattern=r"^topup_\d+$"))
    app.add_handler(CallbackQueryHandler(paybal_natal, pattern="^paybal_natal$"))
    app.add_handler(CallbackQueryHandler(paybal_syn, pattern=r"^paybal_syn_\d+$"))
    app.add_handler(CallbackQueryHandler(show_solar, pattern="^solar$"))
    app.add_handler(CallbackQueryHandler(show_astro, pattern="^astro$"))
    app.add_handler(CallbackQueryHandler(show_personality_card_paid, pattern="^personality_card$"))
    app.add_handler(CallbackQueryHandler(buy_sub, pattern="^buy_sub$"))
    app.add_handler(CallbackQueryHandler(paybal_sub, pattern="^paybal_sub$"))
    app.add_handler(CallbackQueryHandler(cred_natal, pattern="^crednatal$"))
    app.add_handler(CallbackQueryHandler(cred_syn, pattern=r"^credsyn_\d+$"))
    app.add_handler(CallbackQueryHandler(set_main_partner_cb, pattern=r"^setmain_\d+$"))
    app.add_handler(CallbackQueryHandler(ask_main_partner_cb, pattern=r"^askmain_\d+$"))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND, on_free_text))
    # АУДИТ-ФИКС 1.1: платёж обрабатываем РАНЬШЕ всех (group=-2),
    # чтобы successful_payment не съел ConversationHandler в состоянии FSM.
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, on_paid), group=-2)
    app.add_handler(InlineQueryHandler(inline_share))
    app.add_error_handler(on_error)

    if app.job_queue:
        now = datetime.datetime.now()
        first = (60 - now.minute) * 60 - now.second
        app.job_queue.run_repeating(daily_job, interval=3600,
                                    first=max(5, first))
        # Автобэкап: каждые 6 часов, первый — через 30с после старта.
        app.job_queue.run_repeating(_backup_job, interval=6 * 3600, first=30)
    return app


VERSION = "4.0"


def main():
    print("=" * 56)
    print("  ASTROBOT v" + VERSION + "  —  детальная натальная карта, сильные/слабые планеты, дирижёр карты, ИИ, PDF, сферы")
    print("  Файл : " + os.path.abspath(__file__))
    print("  Папка: " + os.getcwd())
    print("  ADMIN_ID = " + (str(ADMIN_ID) if ADMIN_ID else "НЕ ЗАДАН (всё платно!)"))
    print("=" * 56)
    if not TOKEN:
        raise SystemExit("Задай BOT_TOKEN в .env")
    app = build_app()
    log.info("Bot started (v%s)", VERSION)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
