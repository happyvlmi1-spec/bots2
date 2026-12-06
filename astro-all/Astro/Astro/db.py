# -*- coding: utf-8 -*-
"""SQLite-хранилище: пользователи, партнёры, покупки, PRO, рефералка."""
import sqlite3
import time
import threading
import os

# _LOCK сериализует только ЗАПИСЬ внутри процесса (у SQLite один писатель).
# Соединения сделаны thread-local: каждый поток/воркер получает СВОЁ
# соединение и не конкурирует за единственный объект. Это снимает бутылочное
# горлышко «одно соединение под глобальным локом» и корректно работает на пуле
# потоков PTB. Для 2+ процессов/реплик согласованность обеспечивает сам SQLite
# в режиме WAL (единый файл + busy_timeout), а межпроцессные блокировки
# занятости уже вынесены в таблицу busy_locks.
_LOCK = threading.RLock()
_PATH = "astrobot.db"

_LOCAL = threading.local()
_GEN = 0

# Сколько дней после регистрации «Послание дня» бесплатно и приходит
# автоматически (формируем привычку). Настраивается в .env.
FREE_SIGNDAY_DAYS = int(os.getenv("FREE_SIGNDAY_DAYS", "7") or "7")

# Срок подписки ASTRO по умолчанию (если дни не переданы явно) — из .env.
SUB_DAYS = int(os.getenv("SUB_DAYS", "30") or "30")

# Рубежи стриков, на которых вообще срабатывает награда (список через запятую).


def _streak_milestones_from_env():
    raw = os.getenv("STREAK_MILESTONES", "") or ""
    out = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            n = int(part)
        except ValueError:
            continue
        if n > 0:
            out.append(n)
    return tuple(sorted(set(out))) or (3, 7, 14, 30, 60, 100, 200, 365)


STREAK_MILESTONES = _streak_milestones_from_env()


def set_path(path):
    global _PATH, _GEN
    _PATH = path
    # Инвалидируем thread-local соединения: при следующем _conn() в каждом
    # потоке откроется новое соединение на обновлённый путь.
    _GEN += 1


def _conn():
    # Thread-local соединение: одно на поток, переиспользуется между вызовами.
    c = getattr(_LOCAL, "conn", None)
    if c is not None and getattr(_LOCAL, "gen", -1) == _GEN:
        return c
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    c = sqlite3.connect(_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    # WAL + busy_timeout: конкурентные читатели не блокируют друг друга,
    # писатель один и ждёт освобождения до busy_timeout.
    _mode = None
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA busy_timeout=30000")
        # WAL не растёт бесконечно (авто-checkpoint), меньше износ и риск порчи;
        # foreign_keys для целостности; mmap ускоряет чтение под нагрузкой.
        c.execute("PRAGMA wal_autocheckpoint=1000")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA mmap_size=134217728")
        _row = c.execute("PRAGMA journal_mode").fetchone()
        _mode = _row[0] if _row else None
    except Exception as _e:
        import logging
        logging.getLogger("db").warning("PRAGMA setup failed: %s", _e)
    # АУДИТ-ФИКС 1.12: не проглатываем молча — если WAL не включился,
    # под нагрузкой будет 'database is locked'. Громко предупреждаем.
    if _mode is not None and str(_mode).lower() != "wal":
        import logging
        logging.getLogger("db").warning(
            "WAL НЕ включён (journal_mode=%s) — под нагрузкой возможен "
            "'database is locked'. Проверь файловую систему/права для %s",
            _mode, _PATH)
    _LOCAL.conn = c
    _LOCAL.gen = _GEN
    return c


def init():
    with _LOCK, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            name TEXT,
            birth_year INTEGER, birth_month INTEGER, birth_day INTEGER,
            birth_hour REAL, ut_offset REAL,
            lat REAL, lon REAL, city TEXT, tz TEXT,
            pro_until INTEGER DEFAULT 0,
            daily_optin INTEGER DEFAULT 1,
            referred_by INTEGER,
            referral_credits INTEGER DEFAULT 0,
            streak_count INTEGER DEFAULT 0,
            streak_best INTEGER DEFAULT 0,
            streak_last TEXT,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS partners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER,
            name TEXT,
            birth_year INTEGER, birth_month INTEGER, birth_day INTEGER,
            birth_hour REAL, ut_offset REAL,
            lat REAL, lon REAL, city TEXT, tz TEXT,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS unlocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, kind TEXT, ref TEXT, created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS payments (
            charge_id TEXT PRIMARY KEY,
            user_id INTEGER, kind TEXT, stars INTEGER, created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS free_daily (
            user_id INTEGER, day TEXT,
            PRIMARY KEY (user_id, day)
        );
        CREATE TABLE IF NOT EXISTS feature_usage (
            user_id INTEGER, feature TEXT, day TEXT, cnt INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, feature, day)
        );
        CREATE TABLE IF NOT EXISTS promo_codes (
            code TEXT PRIMARY KEY,
            kind TEXT, days INTEGER, max_uses INTEGER,
            used INTEGER DEFAULT 0, created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS promo_redemptions (
            code TEXT, user_id INTEGER,
            PRIMARY KEY (code, user_id)
        );
        CREATE TABLE IF NOT EXISTS tx (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, kind TEXT, amount INTEGER, note TEXT,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS ai_cache (
            key TEXT PRIMARY KEY,
            value TEXT,
            created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS busy_locks (
            user_id INTEGER PRIMARY KEY,
            until INTEGER
        );
        CREATE TABLE IF NOT EXISTS refunds (
            user_id INTEGER, rkey TEXT, created_at INTEGER,
            PRIMARY KEY (user_id, rkey)
        );
        CREATE TABLE IF NOT EXISTS settlements (
            user_id INTEGER, skey TEXT, state TEXT, created_at INTEGER,
            PRIMARY KEY (user_id, skey)
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, feature TEXT, stage TEXT, created_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS daily_active (
            user_id INTEGER, day TEXT,
            PRIMARY KEY (user_id, day)
        );
        CREATE TABLE IF NOT EXISTS pending_invoices (
            user_id INTEGER, kind TEXT, ref TEXT, until INTEGER,
            PRIMARY KEY (user_id, kind, ref)
        );
        CREATE TABLE IF NOT EXISTS compat_results (
            owner_id INTEGER, other_id INTEGER, other_name TEXT, score INTEGER,
            created_at INTEGER,
            PRIMARY KEY (owner_id, other_id)
        );
        CREATE TABLE IF NOT EXISTS weekly_digest_free (
            user_id INTEGER, week_key TEXT, created_at INTEGER,
            PRIMARY KEY (user_id, week_key)
        );
        """)
        _migrate(c)
        # АУДИТ-ФИКС 1.12: индексы под горячие выборки + дедуп unlocks.
        try:
            c.execute(
                "DELETE FROM unlocks WHERE id NOT IN "
                "(SELECT MIN(id) FROM unlocks GROUP BY user_id, kind, ref)")
        except Exception:
            pass
        try:
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_unlocks "
                      "ON unlocks(user_id, kind, ref)")
        except Exception:
            c.execute("CREATE INDEX IF NOT EXISTS ix_unlocks "
                      "ON unlocks(user_id, kind, ref)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_users_ref "
                  "ON users(referred_by)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_tx_user "
                  "ON tx(user_id, created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_pay_user "
                  "ON payments(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_events_feat "
                  "ON events(feature, stage)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_pending_until "
                  "ON pending_invoices(until)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_compat_owner "
                  "ON compat_results(owner_id, score)")


# Столбцы, которые должны быть в актуальной схеме. Если запускали старую
# версию бота, в существующей БД их может не быть — добавим без потери данных.
_EXPECTED_USER_COLS = {
    "tz": "TEXT",
    "blocked": "INTEGER DEFAULT 0",
    "banned": "INTEGER DEFAULT 0",
    "pro_until": "INTEGER DEFAULT 0",
    "daily_optin": "INTEGER DEFAULT 1",
    "referred_by": "INTEGER",
    "referral_credits": "INTEGER DEFAULT 0",
    "streak_count": "INTEGER DEFAULT 0",
    "streak_best": "INTEGER DEFAULT 0",
    "streak_last": "TEXT",
    "daily_hour": "INTEGER",
    "signday_free_used": "INTEGER DEFAULT 0",
    "signday_last": "TEXT",
    "balance": "INTEGER DEFAULT 0",
    "ref_earned": "INTEGER DEFAULT 0",
    "last_active": "INTEGER",
    "react_stage": "INTEGER DEFAULT 0",
    "week_last": "TEXT",
    "week_free_last": "TEXT",  # АУДИТ-ФИКС 3.5: бесплатный недельный дайджест
    "card_file_id": "TEXT",
    "card_text": "TEXT",
    "time_known": "INTEGER DEFAULT 1",
    "sub_until": "INTEGER DEFAULT 0",
    "main_partner": "INTEGER",
    "partner_last": "TEXT",
    "created_at": "INTEGER",
    "source": "TEXT",
}
_EXPECTED_PARTNER_COLS = {
    "tz": "TEXT",
    "relation": "TEXT",
}


def _migrate(c):
    """Авто-миграция: добавляет недостающие столбцы в старую БД."""
    def cols(table):
        return {r["name"] for r in c.execute("PRAGMA table_info(" + table + ")")}
    # --- ОБЩАЯ БАЗА (Telegram + MAX + VK) -------------------------------
    # Если бот подключён к общей базе, колонка users.sub_until может быть
    # НЕ создана (схему создал MAX/VK-бот через таблицу subscriptions).
    # Тогда подписки из subscriptions копируются в sub_until при каждом
    # чтении — все три бота видят одинаковый срок подписки пользователя.
    if "subscriptions" in {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}:
        try:
            c.execute(
                "UPDATE users SET sub_until=("
                "  SELECT MAX(s.until, COALESCE(users.sub_until,0))"
                "  FROM subscriptions s WHERE s.user_id=users.user_id)"
                " WHERE EXISTS (SELECT 1 FROM subscriptions s"
                "   WHERE s.user_id=users.user_id AND s.until > COALESCE(users.sub_until,0))")
        except sqlite3.OperationalError:
            pass
    have = cols("users")
    for name, ddl in _EXPECTED_USER_COLS.items():
        if name not in have:
            c.execute("ALTER TABLE users ADD COLUMN " + name + " " + ddl)
    havep = cols("partners")
    for name, ddl in _EXPECTED_PARTNER_COLS.items():
        if name not in havep:
            c.execute("ALTER TABLE partners ADD COLUMN " + name + " " + ddl)


def upsert_user(user_id, username=None, name=None, referred_by=None):
    """Создаёт/обновляет. Возвращает {created, referred_by}."""
    with _LOCK, _conn() as c:
        row = c.execute("SELECT user_id FROM users WHERE user_id=?",
                        (user_id,)).fetchone()
        if row:
            c.execute("UPDATE users SET username=COALESCE(?,username),"
                      "name=COALESCE(?,name) WHERE user_id=?",
                      (username, name, user_id))
            return {"created": False, "referred_by": None}
        # реферер должен существовать и не быть самим собой
        valid_ref = None
        if referred_by and referred_by != user_id:
            ex = c.execute("SELECT 1 FROM users WHERE user_id=?",
                           (referred_by,)).fetchone()
            if ex:
                valid_ref = referred_by
        c.execute("INSERT INTO users(user_id,username,name,referred_by,"
                  "created_at) VALUES(?,?,?,?,?)",
                  (user_id, username, name, valid_ref, int(time.time())))
        return {"created": True, "referred_by": valid_ref}


def set_birth(user_id, by, bm, bd, bh, off, lat, lon, city, tz=None,
              time_known=True):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET birth_year=?,birth_month=?,birth_day=?,"
                  "birth_hour=?,ut_offset=?,lat=?,lon=?,city=?,tz=?,"
                  "time_known=? "
                  "WHERE user_id=?",
                  (by, bm, bd, bh, off, lat, lon, city, tz,
                   1 if time_known else 0, user_id))


def get_user(user_id):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT * FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        return dict(r) if r else None


def user_birth(user_id):
    u = get_user(user_id)
    if not u or u["birth_year"] is None:
        return None
    return {"year": u["birth_year"], "month": u["birth_month"],
            "day": u["birth_day"], "hour": u["birth_hour"] or 12.0,
            "ut_offset": u["ut_offset"] or 0.0,
            "lat": u["lat"], "lon": u["lon"],
            "time_known": u.get("time_known", 1) != 0}


def add_partner(owner_id, name, by, bm, bd, bh, off, lat, lon, city, tz=None,
                relation=None):
    with _LOCK, _conn() as c:
        cur = c.execute("INSERT INTO partners(owner_id,name,birth_year,"
                        "birth_month,birth_day,birth_hour,ut_offset,lat,lon,"
                        "city,tz,relation,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (owner_id, name, by, bm, bd, bh, off, lat, lon, city,
                         tz, relation, int(time.time())))
        return cur.lastrowid


def list_partners(owner_id):
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT * FROM partners WHERE owner_id=? "
                         "ORDER BY id DESC", (owner_id,)).fetchall()
        return [dict(r) for r in rows]


def get_partner(pid):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT * FROM partners WHERE id=?", (pid,)).fetchone()
        return dict(r) if r else None


def partner_birth(p):
    return {"year": p["birth_year"], "month": p["birth_month"],
            "day": p["birth_day"], "hour": p["birth_hour"] or 12.0,
            "ut_offset": p["ut_offset"] or 0.0,
            "lat": p["lat"], "lon": p["lon"]}


def is_pro(user_id):
    """Полный доступ = куплен разбор натальной карты (мастер-ключ)."""
    return has_unlock(user_id, "natal", "self")


def grant_pro(user_id, days=30):
    """Открыть полный доступ = выдать мастер-ключ (разбор натальной карты)."""
    if not has_unlock(user_id, "natal", "self"):
        add_unlock(user_id, "natal", "self")
    return 0


def add_unlock(user_id, kind, ref):
    with _LOCK, _conn() as c:
        # АУДИТ-ФИКС 1.12: OR IGNORE + нормализация ref — не плодим дубли.
        c.execute("INSERT OR IGNORE INTO unlocks(user_id,kind,ref,created_at) "
                  "VALUES(?,?,?,?)",
                  (user_id, kind, str(ref), int(time.time())))


def has_unlock(user_id, kind, ref):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT 1 FROM unlocks WHERE user_id=? AND kind=? "
                      "AND ref=?", (user_id, kind, ref)).fetchone()
        return bool(r)


def record_payment(charge_id, user_id, kind, stars):
    """True — платёж записан впервые; False — дубликат (повторная доставка)."""
    with _LOCK, _conn() as c:
        cur = c.execute("INSERT OR IGNORE INTO payments(charge_id,user_id,kind,"
                        "stars,created_at) VALUES(?,?,?,?,?)",
                        (charge_id, user_id, kind, stars, int(time.time())))
        return cur.rowcount > 0


def deliver_payment(charge_id, user_id, payload, stars):
    """АУДИТ-ФИКС 1.2: запись платежа И выдача услуги — в ОДНОЙ транзакции.

    Если процесс упадёт внутри — откатится целиком, и повторная доставка
    Telegram корректно выдаст услугу (а не отбросит как «дубль»).
    Возвращает dict: {new:False} если дубликат, иначе детали выдачи.
    """
    now = int(time.time())
    payload = payload or ""
    with _LOCK, _conn() as c:
        cur = c.execute("INSERT OR IGNORE INTO payments(charge_id,user_id,kind,"
                        "stars,created_at) VALUES(?,?,?,?,?)",
                        (charge_id, user_id, payload, stars, now))
        if cur.rowcount <= 0:
            return {"new": False}
        res = {"new": True, "kind": None}
        if payload.startswith("topup_"):
            try:
                amt = int(payload.split("_")[1])
            except Exception:
                amt = int(stars)
            c.execute("UPDATE users SET balance=COALESCE(balance,0)+? "
                      "WHERE user_id=?", (amt, user_id))
            _add_tx(c, user_id, "topup", amt, "Пополнение Stars")
            u = c.execute("SELECT referred_by, balance FROM users WHERE user_id=?",
                          (user_id,)).fetchone()
            bal = int(u["balance"]) if u and u["balance"] else amt
            ref = u["referred_by"] if u else None
            payout = 0
            if ref:
                payout = min(int(amt * REF_CASHBACK_RATE), REF_CASHBACK_CAP_PER_TX)
                since = now - 86400
                earned24 = c.execute(
                    "SELECT COALESCE(SUM(amount),0) FROM tx "
                    "WHERE user_id=? AND kind='ref_bonus' AND created_at>=?",
                    (ref, since)).fetchone()[0]
                room = REF_CASHBACK_CAP_24H - int(earned24 or 0)
                payout = max(0, min(payout, room))
                if payout > 0:
                    c.execute("UPDATE users SET balance=COALESCE(balance,0)+? "
                              "WHERE user_id=?", (payout, ref))
                    _add_tx(c, ref, "ref_bonus", payout,
                            "кэшбэк с пополнения друга " + str(user_id))
            res.update({"kind": "topup", "amount": amt, "balance": bal,
                        "referrer": ref, "payout": payout})
        elif payload.startswith("sub_"):
            try:
                days = int(payload.split("_")[1])
            except Exception:
                days = 30
            r = c.execute("SELECT sub_until FROM users WHERE user_id=?",
                          (user_id,)).fetchone()
            base = max(now, int((r["sub_until"] if r and r["sub_until"] else 0) or 0))
            until = base + int(days) * 86400
            c.execute("UPDATE users SET sub_until=? WHERE user_id=?", (until, user_id))
            res.update({"kind": "sub", "days": days, "until": until})
        elif payload == "unlock_natal_self":
            c.execute("INSERT OR IGNORE INTO unlocks(user_id,kind,ref,created_at) "
                      "VALUES(?,?,?,?)", (user_id, "natal", "self", now))
            res.update({"kind": "natal"})
        elif payload.startswith("unlock_syn_"):
            pid = payload.split("_")[2] if len(payload.split("_")) > 2 else ""
            c.execute("INSERT OR IGNORE INTO unlocks(user_id,kind,ref,created_at) "
                      "VALUES(?,?,?,?)", (user_id, "syn", str(pid), now))
            res.update({"kind": "syn", "pid": pid})
        return res


def set_source(user_id, source):
    """UTM-источник трафика (?start=src_...). Пишется только один раз."""
    if not source:
        return
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET source=COALESCE(source, ?) WHERE user_id=?",
                  (str(source)[:64], user_id))


def source_breakdown(limit=15):
    """Разрез «источник → регистрации → оплатившие» для /stats."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT COALESCE(source, '(прямой/реф)') AS src, "
            "COUNT(*) AS regs, "
            "SUM(CASE WHEN EXISTS(SELECT 1 FROM payments p "
            "                     WHERE p.user_id=u.user_id) THEN 1 ELSE 0 END) AS paid "
            "FROM users u GROUP BY src ORDER BY regs DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def delete_user(user_id):
    """Полное удаление данных пользователя (GDPR / «удалить мои данные»)."""
    with _LOCK, _conn() as c:
        for sql in (
            "DELETE FROM partners WHERE owner_id=?",
            "DELETE FROM unlocks WHERE user_id=?",
            "DELETE FROM payments WHERE user_id=?",
            "DELETE FROM free_daily WHERE user_id=?",
            "DELETE FROM feature_usage WHERE user_id=?",
            "DELETE FROM promo_redemptions WHERE user_id=?",
            "DELETE FROM tx WHERE user_id=?",
            "DELETE FROM users WHERE user_id=?",
        ):
            try:
                c.execute(sql, (user_id,))
            except Exception:
                pass


def find_payment(charge_id):
    """Возвращает оплату по charge_id (для возврата звёзд)."""
    with _LOCK, _conn() as c:
        r = c.execute("SELECT charge_id,user_id,kind,stars FROM payments "
                      "WHERE charge_id=?", (charge_id,)).fetchone()
        return dict(r) if r else None


# ---------- рефералка ----------
def add_referral_credit(user_id, n=1):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET referral_credits="
                  "COALESCE(referral_credits,0)+? WHERE user_id=?",
                  (n, user_id))


def get_referral_credits(user_id):
    u = get_user(user_id)
    return int(u["referral_credits"] or 0) if u else 0


def count_referrals(user_id):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT COUNT(*) n FROM users WHERE referred_by=?",
                      (user_id,)).fetchone()
        return r["n"]


def has_free_daily(user_id, day):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT 1 FROM free_daily WHERE user_id=? AND day=?",
                      (user_id, day)).fetchone()
        return bool(r)


def use_free_daily(user_id, day):
    """Тратит 1 кредит на полный прогноз сегодня. True если удалось."""
    with _LOCK, _conn() as c:
        if c.execute("SELECT 1 FROM free_daily WHERE user_id=? AND day=?",
                     (user_id, day)).fetchone():
            return True  # уже открыт сегодня
        u = c.execute("SELECT referral_credits FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        credits = int(u["referral_credits"] or 0) if u else 0
        if credits <= 0:
            return False
        c.execute("UPDATE users SET referral_credits=referral_credits-1 "
                  "WHERE user_id=?", (user_id,))
        c.execute("INSERT OR IGNORE INTO free_daily(user_id,day) VALUES(?,?)",
                  (user_id, day))
        return True


def daily_optin_users():
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT user_id FROM users WHERE daily_optin=1 "
                         "AND birth_year IS NOT NULL").fetchall()
        return [r["user_id"] for r in rows]


def set_daily_optin(user_id, val):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET daily_optin=? WHERE user_id=?",
                  (1 if val else 0, user_id))


def stats():
    with _LOCK, _conn() as c:
        total = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        pro = c.execute("SELECT COUNT(DISTINCT user_id) n FROM unlocks "
                        "WHERE kind='natal' AND ref='self'").fetchone()["n"]
        refs = c.execute("SELECT COUNT(*) n FROM users WHERE referred_by "
                         "IS NOT NULL").fetchone()["n"]
        pays = c.execute("SELECT COUNT(*) n, COALESCE(SUM(stars),0) s "
                         "FROM payments").fetchone()
        return {"users": total, "pro": pro, "referrals": refs,
                "payments": pays["n"], "stars": pays["s"]}


# ---------- время ежедневной рассылки ----------
def get_daily_hour(user_id):
    u = get_user(user_id)
    if u and u["daily_hour"] is not None:
        return int(u["daily_hour"])
    return None


def set_daily_hour(user_id, hour):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET daily_hour=? WHERE user_id=?",
                  (int(hour), user_id))


def daily_optin_users_at(hour, default_hour):
    """Пользователи, которым нужно отправить прогноз в этот час (UTC)."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users WHERE daily_optin=1 "
            "AND birth_year IS NOT NULL "
            "AND COALESCE(daily_hour, ?)=?",
            (default_hour, hour)).fetchall()
        return [r["user_id"] for r in rows]


# ---------- лимиты на функции (бесплатные попытки в день) ----------
def feature_count_today(user_id, feature, day):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT cnt FROM feature_usage WHERE user_id=? "
                      "AND feature=? AND day=?",
                      (user_id, feature, day)).fetchone()
        return int(r["cnt"]) if r else 0


def use_feature_today(user_id, feature, day, limit):
    """Тратит 1 бесплатную попытку. True — разрешено и учтено."""
    with _LOCK, _conn() as c:
        r = c.execute("SELECT cnt FROM feature_usage WHERE user_id=? "
                      "AND feature=? AND day=?",
                      (user_id, feature, day)).fetchone()
        cnt = int(r["cnt"]) if r else 0
        if cnt >= limit:
            return False
        if r:
            c.execute("UPDATE feature_usage SET cnt=cnt+1 WHERE user_id=? "
                      "AND feature=? AND day=?", (user_id, feature, day))
        else:
            c.execute("INSERT INTO feature_usage(user_id,feature,day,cnt) "
                      "VALUES(?,?,?,1)", (user_id, feature, day))
        return True


# ---------- промокоды ----------
def create_promo(code, kind, days, max_uses):
    code = code.strip().upper()
    with _LOCK, _conn() as c:
        c.execute("INSERT OR REPLACE INTO promo_codes(code,kind,days,"
                  "max_uses,used,created_at) VALUES(?,?,?,?,"
                  "COALESCE((SELECT used FROM promo_codes WHERE code=?),0),?)",
                  (code, kind, days, max_uses, code, int(time.time())))
    return code


def redeem_promo(code, user_id):
    """Активирует промокод. Возвращает dict {ok, reason, kind, days}."""
    code = (code or "").strip().upper()
    with _LOCK, _conn() as c:
        p = c.execute("SELECT * FROM promo_codes WHERE code=?",
                      (code,)).fetchone()
        if not p:
            return {"ok": False, "reason": "not_found"}
        if c.execute("SELECT 1 FROM promo_redemptions WHERE code=? "
                     "AND user_id=?", (code, user_id)).fetchone():
            return {"ok": False, "reason": "already"}
        if p["max_uses"] and p["used"] >= p["max_uses"]:
            return {"ok": False, "reason": "exhausted"}
        c.execute("INSERT INTO promo_redemptions(code,user_id) VALUES(?,?)",
                  (code, user_id))
        c.execute("UPDATE promo_codes SET used=used+1 WHERE code=?", (code,))
        return {"ok": True, "kind": p["kind"], "days": p["days"]}


# ---------- лидерборд рефералов ----------
def top_referrers(limit=10):
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT u.referred_by AS rid, COUNT(*) AS n, "
            "(SELECT name FROM users WHERE user_id=u.referred_by) AS nm, "
            "(SELECT username FROM users WHERE user_id=u.referred_by) AS un "
            "FROM users u WHERE u.referred_by IS NOT NULL "
            "GROUP BY u.referred_by ORDER BY n DESC LIMIT ?",
            (limit,)).fetchall()
        return [{"user_id": r["rid"], "count": r["n"],
                 "name": r["nm"], "username": r["un"]} for r in rows]


def revenue():
    with _LOCK, _conn() as c:
        r = c.execute("SELECT COALESCE(SUM(stars),0) s, COUNT(*) n "
                      "FROM payments").fetchone()
        return {"stars": r["s"], "count": r["n"]}



# ---------- стрики (дни подряд) ----------
def touch_streak(user_id, today):
    """Отмечает заход в дневной прогноз. {count,best,advanced,milestone}."""
    import datetime as _dt
    with _LOCK, _conn() as c:
        u = c.execute("SELECT streak_count, streak_best, streak_last "
                      "FROM users WHERE user_id=?", (user_id,)).fetchone()
        if not u:
            return {"count": 0, "best": 0, "advanced": False, "milestone": 0}
        last = u["streak_last"]
        cnt = int(u["streak_count"] or 0)
        best = int(u["streak_best"] or 0)
        if last == today:
            return {"count": cnt, "best": best, "advanced": False, "milestone": 0}
        try:
            yesterday = (_dt.date.fromisoformat(today) -
                         _dt.timedelta(days=1)).isoformat()
        except Exception:
            yesterday = None
        cnt = cnt + 1 if last and last == yesterday else 1
        best = max(best, cnt)
        c.execute("UPDATE users SET streak_count=?, streak_best=?, "
                  "streak_last=? WHERE user_id=?", (cnt, best, today, user_id))
        milestone = cnt if cnt in STREAK_MILESTONES else 0
        return {"count": cnt, "best": best, "advanced": True, "milestone": milestone}


def streak_info(user_id):
    u = get_user(user_id)
    if not u:
        return {"count": 0, "best": 0, "last": None}
    return {"count": int(u["streak_count"] or 0),
            "best": int(u["streak_best"] or 0), "last": u["streak_last"]}


def set_last_card(user_id, file_id, text=""):
    """Сохраняет file_id и подпись последней карточки для inline-шеринга.
    Переживает рестарт бота, в отличие от ctx.user_data."""
    if not file_id:
        return
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET card_file_id=?, card_text=? WHERE user_id=?",
                  (file_id, text or "", user_id))


def get_last_card(user_id):
    """Последняя карточка пользователя {file_id, text} или None."""
    u = get_user(user_id)
    if not u:
        return None
    try:
        fid = u["card_file_id"]
    except Exception:
        fid = None
    if not fid:
        return None
    try:
        txt = u["card_text"]
    except Exception:
        txt = ""
    return {"file_id": fid, "text": txt or ""}


# ---------------------------------------------------------------------------
# Послание дня (signday): первое бесплатно, авто-рассылка как награда за реферала
# ---------------------------------------------------------------------------
def signday_used_free(user_id):
    """Использовал ли пользователь своё первое бесплатное послание дня."""
    u = get_user(user_id)
    if not u:
        return False
    try:
        return bool(u["signday_free_used"])
    except Exception:
        return False


def mark_signday_free(user_id):
    """Отметить, что бесплатное послание дня выдано."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET signday_free_used=1 WHERE user_id=?",
                  (user_id,))


def signday_free_window(user_id, free_days=FREE_SIGNDAY_DAYS):
    """Первые free_days после регистрации послание дня бесплатно (привычка)."""
    u = get_user(user_id)
    if not u:
        return False
    try:
        created = u["created_at"] or 0
    except Exception:
        created = 0
    if not created:
        return True
    return int(time.time()) - int(created) <= free_days * 86400


def get_signday_last(user_id):
    """Дата (ISO) последней авто-отправки послания дня, чтобы не дублировать."""
    u = get_user(user_id)
    if not u:
        return None
    try:
        return u["signday_last"]
    except Exception:
        return None


def set_signday_last(user_id, day):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET signday_last=? WHERE user_id=?",
                  (day, user_id))


def signday_auto_users_at(hour, default_hour, free_days=FREE_SIGNDAY_DAYS):
    """Кому слать авто-послание дня в этот час (UTC).

    Первые free_days после регистрации — всем (формируем привычку), далее —
    тем, кто пригласил хотя бы одного друга ИЛИ открыл полный разбор карты.
    """
    cutoff = int(time.time()) - free_days * 86400
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users u WHERE daily_optin=1 "
            "AND birth_year IS NOT NULL "
            "AND COALESCE(daily_hour, ?)=? "
            "AND ( COALESCE(created_at, 0) >= ? "
            "      OR EXISTS (SELECT 1 FROM users r WHERE r.referred_by=u.user_id) "
            "      OR EXISTS (SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id "
            "                 AND k.kind='natal' AND k.ref='self') )",
            (default_hour, hour, cutoff)).fetchall()
        return [r["user_id"] for r in rows]


def signday_auto_users_due(hour, default_hour, today, free_days=FREE_SIGNDAY_DAYS):
    """Кому послание дня СЕГОДНЯ ещё не ушло, а назначенный час уже наступил.

    В отличие от signday_auto_users_at (точное совпадение часа) здесь берём
    всех, у кого час рассылки <= текущего И за сегодня доставки ещё не было.
    Это даёт «догон»: если дешёвая модель лежала в их час — отправим позже,
    как только она поднимется (daily_job вызывается каждый час).
    """
    cutoff = int(time.time()) - free_days * 86400
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users u WHERE daily_optin=1 "
            "AND birth_year IS NOT NULL "
            "AND COALESCE(daily_hour, ?) <= ? "
            "AND COALESCE(signday_last, '') <> ? "
            "AND ( COALESCE(created_at, 0) >= ? "
            "      OR EXISTS (SELECT 1 FROM users r WHERE r.referred_by=u.user_id) "
            "      OR EXISTS (SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id "
            "                 AND k.kind='natal' AND k.ref='self') "
            "      OR COALESCE(u.sub_until, 0) > CAST(strftime('%s','now') AS INTEGER) )",
            (default_hour, hour, today, cutoff)).fetchall()
        return [r["user_id"] for r in rows]


# ---------------------------------------------------------------------------
# Баланс (1 звезда = 1 рубль), реферальные 25% от пополнений друзей
# ---------------------------------------------------------------------------
def get_balance(user_id):
    u = get_user(user_id)
    try:
        return int((u or {}).get("balance") or 0)
    except Exception:
        return 0


def ref_earned(user_id):
    u = get_user(user_id)
    try:
        return int((u or {}).get("ref_earned") or 0)
    except Exception:
        return 0


def _add_tx(c, user_id, kind, amount, note=""):
    c.execute("INSERT INTO tx(user_id,kind,amount,note,created_at) "
              "VALUES(?,?,?,?,?)",
              (user_id, kind, int(amount), note, int(time.time())))


def add_balance(user_id, rub, kind="adjust", note=""):
    """Зачислить рубли на баланс. Возвращает новый баланс."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+? "
                  "WHERE user_id=?", (int(rub), user_id))
        _add_tx(c, user_id, kind, rub, note)
        r = c.execute("SELECT balance FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        return int(r["balance"]) if r else 0


def spend_balance(user_id, rub, note=""):
    """Списать рубли с баланса. True если хватило средств (атомарно)."""
    rub = int(rub)
    with _LOCK, _conn() as c:
        # АУДИТ-ФИКС 1.4: условный UPDATE — атомарно и между воркерами.
        cur = c.execute("UPDATE users SET balance=balance-? "
                        "WHERE user_id=? AND balance>=?", (rub, user_id, rub))
        if cur.rowcount == 0:
            return False
        _add_tx(c, user_id, "spend", -rub, note)
        return True


# --- Реферальный кэшбэк: ставка и анти-абуз лимиты -------------------------
# Все три значения настраиваются в .env.
REF_CASHBACK_PERCENT = int(os.getenv("REF_CASHBACK_PERCENT", "25") or "25")
REF_CASHBACK_RATE = REF_CASHBACK_PERCENT / 100.0   # доля от пополнения друга
REF_CASHBACK_CAP_PER_TX = int(os.getenv("REF_CASHBACK_CAP_PER_TX", "250") or "250")
REF_CASHBACK_CAP_24H = int(os.getenv("REF_CASHBACK_CAP_24H", "750") or "750")


def topup_stars(user_id, stars):
    """Пополнение звёздами -> рубли 1:1. Реферер получает кэшбэк на баланс
    с потолком на одно пополнение и за 24 часа (анти-фарм через крупные
    пополнения/возвраты). Возвращает {balance, referrer, payout}."""
    stars = int(stars)
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+? "
                  "WHERE user_id=?", (stars, user_id))
        _add_tx(c, user_id, "topup", stars, "stars")
        u = c.execute("SELECT referred_by, balance FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        bal = int(u["balance"]) if u else stars
        ref = u["referred_by"] if u else None
        payout = 0
        if ref:
            payout = int(stars * REF_CASHBACK_RATE)
            # потолок на одно пополнение
            payout = min(payout, REF_CASHBACK_CAP_PER_TX)
            # потолок за последние 24 часа (скользящее окно) — анти-фарм
            since = int(time.time()) - 86400
            earned24 = c.execute(
                "SELECT COALESCE(SUM(amount),0) FROM tx "
                "WHERE user_id=? AND kind='ref_bonus' AND created_at>=?",
                (ref, since)).fetchone()[0]
            room = REF_CASHBACK_CAP_24H - int(earned24 or 0)
            payout = max(0, min(payout, room))
            if payout > 0:
                c.execute("UPDATE users SET balance=COALESCE(balance,0)+?, "
                          "ref_earned=COALESCE(ref_earned,0)+? "
                          "WHERE user_id=?", (payout, payout, ref))
                _add_tx(c, ref, "ref_bonus", payout,
                        "кэшбэк с пополнения друга " + str(user_id))
        return {"balance": bal, "referrer": ref, "payout": payout}


def recent_tx(user_id, limit=8):
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT kind,amount,note,created_at FROM tx "
                         "WHERE user_id=? ORDER BY id DESC LIMIT ?",
                         (user_id, limit)).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Активность и реактивационные пуши
# ---------------------------------------------------------------------------
def touch_active(user_id):
    """Любое действие пользователя: обновляем активность, сбрасываем этап пушей."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET last_active=?, react_stage=0 "
                  "WHERE user_id=?", (int(time.time()), user_id))
        # юзер снова активен — если был помечен заблокированным (Forbidden),
        # значит разблокировал бота: восстанавливаем ежедневные пуши.
        c.execute("UPDATE users SET blocked=0, daily_optin=1 "
                  "WHERE user_id=? AND blocked=1", (user_id,))
        day = time.strftime("%Y-%m-%d", time.gmtime())
        c.execute("INSERT OR IGNORE INTO daily_active(user_id, day) VALUES(?,?)",
                  (user_id, day))


def inactive_users(min_days, stage):
    """Кому слать реактивацию этапа `stage`: есть карта, не заходил >= min_days,
    этот этап ещё не отправляли."""
    cutoff = int(time.time()) - int(min_days * 86400)
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users WHERE birth_year IS NOT NULL "
            "AND COALESCE(react_stage,0) < ? "
            "AND last_active IS NOT NULL AND last_active <= ?",
            (stage, cutoff)).fetchall()
        return [r["user_id"] for r in rows]


def set_react_stage(user_id, stage):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET react_stage=? WHERE user_id=?",
                  (int(stage), user_id))


# ---------------------------------------------------------------------------
# Еженедельный персональный гороскоп (полный доступ)
# ---------------------------------------------------------------------------
def weekly_users(week_key):
    """Кому слать недельный гороскоп: открывшим полный разбор (мастер-ключ)."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users u WHERE birth_year IS NOT NULL "
            "AND daily_optin=1 "
            "AND EXISTS (SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id "
            "            AND k.kind='natal' AND k.ref='self') "
            "AND COALESCE(week_last,'') <> ?",
            (week_key,)).fetchall()
        return [r["user_id"] for r in rows]


def set_week_last(user_id, key):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET week_last=? WHERE user_id=?",
                  (key, user_id))


def weekly_free_users(week_key):
    """АУДИТ-ФИКС 3.5: кому слать БЕСПЛАТНЫЙ недельный дайджест:
    всем активным с данными рождения, кому ещё не слали на этой неделе."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users "
            "WHERE birth_year IS NOT NULL "
            "AND daily_optin=1 AND COALESCE(blocked,0)=0 "
            "AND COALESCE(banned,0)=0 "
            "AND COALESCE(week_free_last,'') <> ?",
            (week_key,)).fetchall()
        return [r["user_id"] for r in rows]


def set_week_free_last(user_id, key):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET week_free_last=? WHERE user_id=?",
                  (key, user_id))


# ===========================================================================
# АУДИТ-ФИКС: атомарная покупка с баланса (устраняет двойное списание при
# кликерстве). Проверка "уже куплено" + проверка баланса + списание + выдача —
# всё в ОДНОЙ транзакции под _LOCK, никаких гонок check-then-act.
# ===========================================================================
def purchase_unlock(user_id, kind, ref, price, note=""):
    """Атомарная покупка разбора с баланса.

    Важно: BEGIN IMMEDIATE закрывает межпроцессную гонку "проверил unlock ->
    списал баланс -> INSERT OR IGNORE". Без него две реплики могли списать
    деньги дважды за один и тот же unlock.
    """
    ref = str(ref)
    price = int(price)
    now = int(time.time())
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=? LIMIT 1",
            (user_id, kind, ref)).fetchone()
        if row:
            return {"ok": False, "reason": "already"}
        cur = c.execute("UPDATE users SET balance = COALESCE(balance,0) - ? "
                        "WHERE user_id=? AND COALESCE(balance,0)>=?",
                        (price, user_id, price))
        if cur.rowcount == 0:
            br = c.execute("SELECT COALESCE(balance,0) AS balance FROM users WHERE user_id=?",
                           (user_id,)).fetchone()
            bal = (br["balance"] if br else 0) or 0
            return {"ok": False, "reason": "no_funds", "balance": bal}
        c.execute("INSERT INTO unlocks(user_id, kind, ref, created_at) "
                  "VALUES(?,?,?,?)", (user_id, kind, ref, now))
        c.execute("INSERT INTO tx(user_id, kind, amount, note, created_at) "
                  "VALUES(?,?,?,?,?)", (user_id, "spend", -price, note, now))
        br = c.execute("SELECT COALESCE(balance,0) AS balance FROM users WHERE user_id=?",
                       (user_id,)).fetchone()
        return {"ok": True, "balance": (br["balance"] if br else 0) or 0}

def _cache_cols(c):
    """Кэш-колонки в общей базе: TG-схема (key/created_at) или MAX/VK
    (cache_key/updated_at). Кеш инвалидируется при смене пути к БД."""
    global _CACHE_COLPAIR, _CACHE_COLPATH
    if _CACHE_COLPAIR is None or _CACHE_COLPATH != _PATH:
        names = {r[1] for r in c.execute("PRAGMA table_info(ai_cache)")}
        if "cache_key" in names:
            _CACHE_COLPAIR = ("cache_key", "updated_at")
        else:
            _CACHE_COLPAIR = ("key", "created_at")
        _CACHE_COLPATH = _PATH
    return _CACHE_COLPAIR


_CACHE_COLPAIR = None
_CACHE_COLPATH = None


def cache_get(key):
    for _retry in range(2):
        try:
            with _LOCK, _conn() as c:
                kcol, _ = _cache_cols(c)
                r = c.execute("SELECT value FROM ai_cache WHERE %s=?" % kcol,
                              (key,)).fetchone()
                return r["value"] if r else None
        except sqlite3.OperationalError:
            global _CACHE_COLPAIR
            _CACHE_COLPAIR = None  # схема сменилась (миграция другой платформы)
    raise


def cache_set(key, value):
    with _LOCK, _conn() as c:
        kcol, tcol = _cache_cols(c)
        try:
            c.execute("INSERT OR REPLACE INTO ai_cache(%s,value,%s) "
                      "VALUES(?,?,?)" % (kcol, tcol),
                      (key, value, int(time.time())))
        except sqlite3.OperationalError:
            # старая TG-таблица в общей базе уже мигрирована VK-ботом -> retry
            global _CACHE_COLPAIR
            _CACHE_COLPAIR = None
            kcol, tcol = _cache_cols(c)
            c.execute("INSERT OR REPLACE INTO ai_cache(%s,value,%s) "
                      "VALUES(?,?,?)" % (kcol, tcol),
                      (key, value, int(time.time())))


def cache_clear(prefix=""):
    with _LOCK, _conn() as c:
        kcol, _ = _cache_cols(c)
        if prefix:
            c.execute("DELETE FROM ai_cache WHERE %s LIKE ?" % kcol,
                      (prefix + "%",))
        else:
            c.execute("DELETE FROM ai_cache")


# ---------------------------------------------------------------------------
# Подписка ASTRO, кросс-процессный busy-lock, возвраты на баланс, трата бонусов
# на разбор и основной партнёр для мониторинга совместимости.
# ---------------------------------------------------------------------------
def sub_until_ts(user_id):
    u = get_user(user_id)
    try:
        own = int((u or {}).get("sub_until") or 0)
    except Exception:
        own = 0
    # Общая база (VK/MAX-боты пишут подписку в таблицу subscriptions):
    # берём максимум из обеих колонок, чтобы подписка, купленная в любом
    # мессенджере, действовала и здесь.
    try:
        with _LOCK:
            c = _conn()
            has = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='subscriptions'").fetchone()
            if has:
                r = c.execute("SELECT until FROM subscriptions WHERE user_id=?",
                              (user_id,)).fetchone()
                if r and int(r[0] or 0) > own:
                    own = int(r[0] or 0)
    except Exception:
        pass
    return own


def is_sub(user_id):
    return sub_until_ts(user_id) > int(time.time())


def grant_sub(user_id, days=None):
    """Продлевает подписку ASTRO (от текущего конца или от сейчас). Вернёт ts конца."""
    days = SUB_DAYS if days is None else days
    now = int(time.time())
    with _LOCK, _conn() as c:
        r = c.execute("SELECT sub_until FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        base = max(now, int((r["sub_until"] if r and r["sub_until"] else 0) or 0))
        until = base + int(days) * 86400
        c.execute("UPDATE users SET sub_until=? WHERE user_id=?", (until, user_id))
        return until


def buy_sub_balance(user_id, price, days=None):
    """Покупка подписки с баланса (межпроцессно-атомарно)."""
    days = SUB_DAYS if days is None else days
    price = int(price)
    now = int(time.time())
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT COALESCE(balance,0) AS balance, sub_until FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        bal = int(r["balance"]) if r else 0
        base = max(now, int((r["sub_until"] if r and r["sub_until"] else 0) or 0))
        until = base + int(days) * 86400
        cur = c.execute("UPDATE users SET balance=COALESCE(balance,0)-?, sub_until=? "
                        "WHERE user_id=? AND COALESCE(balance,0)>=?",
                        (price, until, user_id, price))
        if cur.rowcount == 0:
            return {"ok": False, "reason": "no_funds", "balance": bal}
        _add_tx(c, user_id, "spend", -price, "Подписка ASTRO " + str(days) + "д")
        return {"ok": True, "balance": bal - price, "until": until}

def acquire_busy(user_id, ttl=180):
    """Кросс-процессный анти-кликерский замок, атомарный через BEGIN IMMEDIATE."""
    now = int(time.time())
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT until FROM busy_locks WHERE user_id=?",
                      (user_id,)).fetchone()
        if r and int(r["until"] or 0) > now:
            return False
        c.execute("INSERT INTO busy_locks(user_id, until) VALUES(?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET until=excluded.until",
                  (user_id, now + int(ttl)))
        return True

def release_busy(user_id):
    with _LOCK, _conn() as c:
        c.execute("DELETE FROM busy_locks WHERE user_id=?", (user_id,))


def refund_to_balance(user_id, amount, rkey, note=""):
    """Возврат на баланс при несостоявшемся платном разборе. Идемпотентно по rkey:
    за один и тот же оплаченный товар вернём максимум один раз. True — вернули."""
    amount = int(amount)
    with _LOCK, _conn() as c:
        ins = c.execute("INSERT OR IGNORE INTO refunds(user_id, rkey, created_at) "
                        "VALUES(?,?,?)", (user_id, rkey, int(time.time())))
        if ins.rowcount <= 0:
            return False
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+? WHERE user_id=?",
                  (amount, user_id))
        _add_tx(c, user_id, "refund", amount, note or ("Возврат: " + rkey))
        return True


def spend_credits_for_unlock(user_id, kind, ref, cost):
    """Открыть разбор за бонусы (межпроцессно-атомарно)."""
    ref = str(ref)
    cost = int(cost)
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=? "
                     "LIMIT 1", (user_id, kind, ref)).fetchone():
            return {"ok": False, "reason": "already"}
        u = c.execute("SELECT COALESCE(referral_credits,0) AS referral_credits FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        credits = int(u["referral_credits"] or 0) if u else 0
        if credits < cost:
            return {"ok": False, "reason": "no_credits", "credits": credits}
        cur = c.execute("UPDATE users SET referral_credits=COALESCE(referral_credits,0)-? "
                        "WHERE user_id=? AND COALESCE(referral_credits,0)>=?",
                        (cost, user_id, cost))
        if cur.rowcount == 0:
            return {"ok": False, "reason": "no_credits", "credits": credits}
        c.execute("INSERT INTO unlocks(user_id, kind, ref, created_at) "
                  "VALUES(?,?,?,?)", (user_id, kind, ref, int(time.time())))
        return {"ok": True, "credits": credits - cost}

def set_main_partner(user_id, pid):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET main_partner=? WHERE user_id=?",
                  (int(pid), user_id))


def get_main_partner(user_id):
    u = get_user(user_id)
    try:
        v = (u or {}).get("main_partner")
        return int(v) if v else None
    except Exception:
        return None


def clear_main_partner(user_id):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET main_partner=NULL WHERE user_id=?", (user_id,))


def set_partner_last(user_id, day):
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET partner_last=? WHERE user_id=?", (day, user_id))


def partner_push_users(today):
    """Кому слать прогноз по основному партнёру сегодня (ещё не слали)."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id, main_partner FROM users WHERE daily_optin=1 "
            "AND birth_year IS NOT NULL AND main_partner IS NOT NULL "
            "AND COALESCE(partner_last,'') <> ?", (today,)).fetchall()
        return [(r["user_id"], r["main_partner"]) for r in rows]


# ---------------------------------------------------------------------------
# QA-лок: «выдача ИЛИ возврат, но не оба». Атомарный лимит. События-воронка.
# ---------------------------------------------------------------------------
def claim_delivery(user_id, kind, ref):
    """Помечает платный разбор как успешно выданный. False — если по нему
    уже был сделан возврат (тогда контент показывать нельзя)."""
    skey = str(kind) + ":" + str(ref)
    with _LOCK, _conn() as c:
        row = c.execute("SELECT state FROM settlements WHERE user_id=? AND skey=?",
                        (user_id, skey)).fetchone()
        if row:
            return row["state"] == "delivered"
        c.execute("INSERT OR IGNORE INTO settlements(user_id, skey, state, created_at) "
                  "VALUES(?,?,?,?)", (user_id, skey, "delivered", int(time.time())))
        return True


def refund_unlock_or_skip(user_id, kind, ref, amount, rkey, note=""):
    """Возврат за платный разбор, который не собрался. Гарантия «выдача
    ИЛИ возврат, но не оба»: если разбор уже был успешно показан (delivered) —
    возврат НЕ делаем. Если возвращаем — снимаем unlock, чтобы повторный
    показ не отдал контент бесплатно. Идемпотентно по rkey. True — вернули."""
    ref = str(ref)
    amount = int(amount)
    skey = str(kind) + ":" + ref
    with _LOCK, _conn() as c:
        row = c.execute("SELECT state FROM settlements WHERE user_id=? AND skey=?",
                        (user_id, skey)).fetchone()
        if row and row["state"] == "delivered":
            return False  # уже выдано — возврат не делаем
        ins = c.execute("INSERT OR IGNORE INTO refunds(user_id, rkey, created_at) "
                        "VALUES(?,?,?)", (user_id, rkey, int(time.time())))
        if ins.rowcount <= 0:
            return False  # уже возвращали по этому ключу
        c.execute("INSERT OR REPLACE INTO settlements(user_id, skey, state, created_at) "
                  "VALUES(?,?,?,?)", (user_id, skey, "refunded", int(time.time())))
        c.execute("DELETE FROM unlocks WHERE user_id=? AND kind=? AND ref=?",
                  (user_id, kind, ref))
        c.execute("UPDATE users SET balance=COALESCE(balance,0)+? WHERE user_id=?",
                  (amount, user_id))
        _add_tx(c, user_id, "refund", amount, note or ("Возврат: " + rkey))
        return True


def try_use_feature_today(user_id, feature, day, limit):
    """Атомарная проверка-инкремент одним UPDATE с условием (без окна гонки).
    True — попытка разрешена и учтена; False — лимит исчерпан."""
    with _LOCK, _conn() as c:
        c.execute("INSERT OR IGNORE INTO feature_usage(user_id,feature,day,cnt) "
                  "VALUES(?,?,?,0)", (user_id, feature, day))
        cur = c.execute("UPDATE feature_usage SET cnt=cnt+1 WHERE user_id=? "
                        "AND feature=? AND day=? AND cnt<?",
                        (user_id, feature, day, int(limit)))
        return cur.rowcount > 0


def release_feature_today(user_id, feature, day):
    """Вернуть ранее зарезервированную попытку (если ИИ не ответил)."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE feature_usage SET cnt=MAX(0,cnt-1) WHERE user_id=? "
                  "AND feature=? AND day=?", (user_id, feature, day))


def log_event(user_id, feature, stage):
    """Событие воронки/когорты (view_paywall, click_buy, invoice_sent, paid, cohort_start)."""
    try:
        with _LOCK, _conn() as c:
            c.execute("INSERT INTO events(user_id,feature,stage,created_at) "
                      "VALUES(?,?,?,?)", (user_id, feature, stage, int(time.time())))
    except Exception:
        pass


def funnel_counts(feature):
    """Уникальные юзеры на каждом этапе воронки для фичи."""
    with _LOCK, _conn() as c:
        out = {}
        for stage in ("view_paywall", "click_buy", "invoice_sent", "paid"):
            r = c.execute("SELECT COUNT(DISTINCT user_id) n FROM events "
                          "WHERE feature=? AND stage=?", (feature, stage)).fetchone()
            out[stage] = int(r["n"]) if r and r["n"] is not None else 0
        return out


def retention_report(cohort_feature, n_days):
    """D{n} retention когорты cohort_feature ('sub'/'partner'): доля юзеров,
    кто был активен на день N+ после старта когорты."""
    import datetime as _d
    today = _d.date.today()
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id, MIN(created_at) ts FROM events "
            "WHERE feature=? AND stage='cohort_start' GROUP BY user_id",
            (cohort_feature,)).fetchall()
        eligible = 0
        retained = 0
        for r in rows:
            start = _d.date.fromtimestamp(int(r["ts"]))
            target = start + _d.timedelta(days=int(n_days))
            if target > today:
                continue  # ещё рано мерить
            eligible += 1
            hit = c.execute(
                "SELECT 1 FROM daily_active WHERE user_id=? AND day>=? LIMIT 1",
                (r["user_id"], target.isoformat())).fetchone()
            if hit:
                retained += 1
        pct = round(100.0 * retained / eligible, 1) if eligible else 0.0
        return {"eligible": eligible, "retained": retained, "pct": pct}


def mark_blocked(user_id):
    """Юзер заблокировал бота (Forbidden): выключаем пуши и помечаем blocked=1,
    чтобы при возвращении (touch_active) автоматически восстановить пуши."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET daily_optin=0, blocked=1 WHERE user_id=?",
                  (user_id,))


# ===========================================================================
# АДМИН-ИНСТРУМЕНТЫ: рассылка, бан спамера, поиск юзера/платежей, компенсации
# ===========================================================================
def broadcast_targets():
    """Кому слать рассылку: все, кроме забаненных и заблокировавших бота."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT user_id FROM users WHERE COALESCE(banned,0)=0 "
            "AND COALESCE(blocked,0)=0").fetchall()
        return [r["user_id"] for r in rows]


def all_user_ids():
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT user_id FROM users").fetchall()
        return [r["user_id"] for r in rows]


def set_banned(user_id, val=True):
    """Бан/разбан спамера. При бане гасим авто-пуши, чтобы не слать забаненному."""
    with _LOCK, _conn() as c:
        c.execute("UPDATE users SET banned=?, daily_optin=? WHERE user_id=?",
                  (1 if val else 0, 0 if val else 1, user_id))


def is_banned(user_id):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT COALESCE(banned,0) b FROM users WHERE user_id=?",
                      (user_id,)).fetchone()
        return bool(r["b"]) if r else False


def payments_of(user_id, limit=10):
    """Последние платежи юзера с charge_id — чтобы админ мог сделать /refund."""
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT charge_id,user_id,kind,stars,created_at FROM payments "
            "WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, int(limit))).fetchall()
        return [dict(r) for r in rows]


def find_user(query):
    """Найти юзера по числовому ID или @username. Возвращает dict|None."""
    q = str(query or "").strip().lstrip("@")
    if not q:
        return None
    with _LOCK, _conn() as c:
        if q.lstrip("-").isdigit():
            r = c.execute("SELECT * FROM users WHERE user_id=?",
                          (int(q),)).fetchone()
            if r:
                return dict(r)
        r = c.execute(
            "SELECT * FROM users WHERE username=? COLLATE NOCASE "
            "ORDER BY COALESCE(last_active,0) DESC LIMIT 1", (q,)).fetchone()
        return dict(r) if r else None


# ===========================================================================
# РЕЗЕРВНОЕ КОПИРОВАНИЕ (автобэкапы)
# ---------------------------------------------------------------------------
# Движок остаётся SQLite в режиме WAL — для одного VPS это самый устойчивый
# вариант «которое не отвалится»: нет отдельного демона БД, который сам может
# упасть. Надёжность данных обеспечиваем горячими консистентными снапшотами
# через официальный online-backup API SQLite (Connection.backup) + проверкой
# целостности копии и ротацией. Весь доступ к БД централизован в этом модуле —
# если в будущем упрёмся в потолок одного писателя, миграция на Postgres
# затронет только db.py.
# ===========================================================================

def create_pending_invoice(user_id, kind, ref, ttl=600):
    """True если можно создать новый Stars-счёт; False если свежий счёт уже есть."""
    ref = str(ref)
    now = int(time.time())
    until = now + int(ttl)
    with _LOCK, _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("DELETE FROM pending_invoices WHERE until<?", (now,))
        row = c.execute("SELECT until FROM pending_invoices WHERE user_id=? AND kind=? AND ref=?",
                        (user_id, kind, ref)).fetchone()
        if row and int(row["until"] or 0) > now:
            return False
        c.execute("INSERT INTO pending_invoices(user_id,kind,ref,until) VALUES(?,?,?,?) "
                  "ON CONFLICT(user_id,kind,ref) DO UPDATE SET until=excluded.until",
                  (user_id, kind, ref, until))
        return True


def clear_pending_invoice(user_id, kind, ref):
    ref = str(ref)
    with _LOCK, _conn() as c:
        c.execute("DELETE FROM pending_invoices WHERE user_id=? AND kind=? AND ref=?",
                  (user_id, kind, ref))


def clear_pending_payload(user_id, payload):
    payload = payload or ""
    if payload == "unlock_natal_self":
        clear_pending_invoice(user_id, "natal", "self")
    elif payload.startswith("unlock_syn_"):
        parts = payload.split("_")
        if len(parts) > 2:
            clear_pending_invoice(user_id, "syn", parts[2])
    elif payload.startswith("sub_"):
        clear_pending_invoice(user_id, "sub", payload.split("_", 1)[1] if "_" in payload else "sub")
    elif payload.startswith("topup_"):
        clear_pending_invoice(user_id, "topup", payload.split("_", 1)[1] if "_" in payload else "topup")


def save_compat_result(owner_id, other_id, other_name, score):
    with _LOCK, _conn() as c:
        c.execute("INSERT INTO compat_results(owner_id,other_id,other_name,score,created_at) "
                  "VALUES(?,?,?,?,?) "
                  "ON CONFLICT(owner_id,other_id) DO UPDATE SET "
                  "other_name=excluded.other_name, score=excluded.score, created_at=excluded.created_at",
                  (owner_id, other_id, (other_name or "Друг")[:80], int(score), int(time.time())))


def top_compat_results(owner_id, limit=10):
    with _LOCK, _conn() as c:
        rows = c.execute("SELECT other_id, other_name, score, created_at FROM compat_results "
                         "WHERE owner_id=? ORDER BY score DESC, created_at DESC LIMIT ?",
                         (owner_id, int(limit))).fetchall()
        return [dict(r) for r in rows]




def compat_count(owner_id):
    with _LOCK, _conn() as c:
        r = c.execute("SELECT COUNT(*) AS n FROM compat_results WHERE owner_id=?",
                      (owner_id,)).fetchone()
        return int(r["n"] or 0) if r else 0

def weekly_free_digest_users(week_key, limit=500):
    """Бесплатный недельный дайджест: прошли онбординг, не купили натал, активны и opt-in."""
    since = int(time.time()) - 14 * 86400
    with _LOCK, _conn() as c:
        rows = c.execute(
            "SELECT u.user_id FROM users u "
            "WHERE u.birth_year IS NOT NULL AND COALESCE(u.daily_optin,1)=1 "
            "AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 "
            "AND COALESCE(u.last_active,0)>=? "
            "AND NOT EXISTS (SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self') "
            "AND NOT EXISTS (SELECT 1 FROM weekly_digest_free w WHERE w.user_id=u.user_id AND w.week_key=?) "
            "LIMIT ?", (since, week_key, int(limit))).fetchall()
        return [r["user_id"] for r in rows]


def mark_weekly_free_digest(user_id, week_key):
    with _LOCK, _conn() as c:
        c.execute("INSERT OR IGNORE INTO weekly_digest_free(user_id,week_key,created_at) VALUES(?,?,?)",
                  (user_id, week_key, int(time.time())))

def db_path():
    return _PATH


def integrity_check():
    """PRAGMA integrity_check рабочей БД: 'ok' или текст ошибки."""
    try:
        with _LOCK:
            c = _conn()
            r = c.execute("PRAGMA integrity_check").fetchone()
            return r[0] if r else "unknown"
    except Exception as e:
        return "error: " + str(e)


def backup_now(dest_dir="backups"):
    """Консистентный горячий бэкап через online-backup API + integrity_check.

    Возвращает путь к файлу снапшота или бросает исключение (если копия не
    прошла проверку целостности). Безопасно вызывать на живом боте.
    """
    os.makedirs(dest_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    dest = os.path.join(dest_dir, "astrobot-" + ts + ".db")
    # АУДИТ-ФИКС 1.12: не держим глобальный _LOCK на всё время копирования
    # (иначе бот замирает для всех). Короткий чекпойнт под локом, а саму
    # копию делаем через ОТДЕЛЬНОЕ соединение (online-backup API
    # безопасен на живой БД в режиме WAL).
    with _LOCK:
        try:
            _conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    src = sqlite3.connect(_PATH, timeout=30)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)  # атомарный online-backup всей БД (без глобального лока)
        finally:
            dst.close()
    finally:
        src.close()
    # проверяем целостность СОЗДАННОЙ копии (а не рабочей БД)
    chk = sqlite3.connect(dest)
    try:
        row = chk.execute("PRAGMA integrity_check").fetchone()
        status = row[0] if row else "unknown"
    finally:
        chk.close()
    if status != "ok":
        raise RuntimeError("backup integrity_check failed: " + str(status))
    return dest


def rotate_backups(dest_dir="backups", keep=28):
    """Оставляем последние `keep` снапшотов, старые удаляем."""
    try:
        files = sorted(
            f for f in os.listdir(dest_dir)
            if f.startswith("astrobot-") and f.endswith(".db"))
    except FileNotFoundError:
        return
    extra = files[:-keep] if len(files) > keep else []
    for f in extra:
        try:
            os.remove(os.path.join(dest_dir, f))
        except Exception:
            pass
