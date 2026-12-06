# -*- coding: utf-8 -*-
"""Общая SQLite-база для всех ботов ASTRO (Telegram, MAX, VK).

КЛЮЧЕВАЯ ИДЕЯ: все три бота работают с ОДНИМ файлом базы (SHARED_DB_PATH),
поэтому один и тот же человек получает одинаковые данные рождения, открытые
разборы, подписку и — главное — ОДИНАКОВЫЙ прогноз: весь AI-кэш (ai_cache)
и результаты совместимости (compat_results) лежат в общей базе. Telegram id
и VK id пользователя — разные числа, поэтому они НИКОГДА не сталкиваются;
каждый мессенджер видит только свои user_id.

Платформа пишется в users.platform при первой регистрации; если пользователь
пришёл из другого мессенджера — это просто другая строка, но кэш прогнозов
общий по content_hash (см. cache_get_by_content).
"""
import os
import sqlite3
import threading
import time

PATH = os.getenv("SHARED_DB_PATH", "astro_shared.db")
LOCK = threading.RLock()
LOCAL = threading.local()


def set_path(p):
    global PATH
    PATH = p
    LOCAL.c = None


def conn():
    c = getattr(LOCAL, "c", None)
    if c is None:
        c = sqlite3.connect(PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.executescript(
            "PRAGMA journal_mode=WAL;"
            " PRAGMA synchronous=NORMAL;"
            " PRAGMA busy_timeout=30000;"
            " PRAGMA foreign_keys=ON;"
        )
        LOCAL.c = c
    return c


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY,
  platform TEXT DEFAULT 'unknown',
  username TEXT, name TEXT,
  birth_year INTEGER, birth_month INTEGER, birth_day INTEGER,
  birth_hour REAL, time_known INTEGER DEFAULT 1, ut_offset REAL,
  lat REAL, lon REAL, city TEXT, tz TEXT,
  daily_optin INTEGER DEFAULT 1, daily_hour INTEGER,
  referred_by INTEGER, referral_credits INTEGER DEFAULT 0,
  streak_count INTEGER DEFAULT 0, streak_best INTEGER DEFAULT 0, streak_last TEXT,
  signday_free_used INTEGER DEFAULT 0, signday_last TEXT,
  react_stage INTEGER DEFAULT 0, week_last TEXT, week_free_last TEXT,
  blocked INTEGER DEFAULT 0, banned INTEGER DEFAULT 0,
  created_at INTEGER, last_active INTEGER
);
CREATE TABLE IF NOT EXISTS partners(
  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, name TEXT,
  birth_year INTEGER, birth_month INTEGER, birth_day INTEGER,
  birth_hour REAL, ut_offset REAL, lat REAL, lon REAL, city TEXT, tz TEXT,
  created_at INTEGER
);
CREATE TABLE IF NOT EXISTS compat_results(
  owner_id INTEGER, other_id INTEGER, other_name TEXT, score INTEGER,
  created_at INTEGER, PRIMARY KEY(owner_id, other_id));
CREATE TABLE IF NOT EXISTS unlocks(
  user_id INTEGER, kind TEXT, ref TEXT, created_at INTEGER,
  PRIMARY KEY(user_id, kind, ref));
CREATE TABLE IF NOT EXISTS subscriptions(
  user_id INTEGER PRIMARY KEY, until INTEGER);
CREATE TABLE IF NOT EXISTS ai_cache(
  cache_key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER, content_hash TEXT);
CREATE INDEX IF NOT EXISTS idx_cache_content ON ai_cache(content_hash);
CREATE TABLE IF NOT EXISTS feature_daily(
  user_id INTEGER, feature TEXT, day TEXT, count INTEGER DEFAULT 0,
  PRIMARY KEY(user_id, feature, day));
CREATE TABLE IF NOT EXISTS main_partners(
  owner_id INTEGER PRIMARY KEY, partner_id INTEGER);
CREATE TABLE IF NOT EXISTS pending_compat(
  user_id INTEGER PRIMARY KEY, other_id INTEGER, created_at INTEGER);
CREATE TABLE IF NOT EXISTS daily_deliveries(
  user_id INTEGER, day TEXT, PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS vk_payments(
  payment_id TEXT PRIMARY KEY, user_id INTEGER, service TEXT, ref TEXT,
  amount INTEGER, status TEXT, created_at INTEGER);
"""


def _migrate_ai_cache(c):
    """Совместимость со СТАРЫМИ схемами ai_cache:
    • Telegram-бот создавал таблицу с колонками key/value/created_at;
    • MAX-бот — с cache_key/value/updated_at (без content_hash).
    Приводим к единой схеме cache_key/value/updated_at/content_hash, ничего
    не теряя. Вызывается ДО createscript(SCHEMA) и после него (идемпотентно)."""
    exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_cache'").fetchone()
    if not exists:
        return
    cols = {r["name"] for r in c.execute("PRAGMA table_info(ai_cache)")}
    if "cache_key" not in cols and "key" in cols:
        c.execute("ALTER TABLE ai_cache RENAME COLUMN key TO cache_key")
        cols.discard("key"); cols.add("cache_key")
    if "updated_at" not in cols and "created_at" in cols:
        c.execute("ALTER TABLE ai_cache RENAME COLUMN created_at TO updated_at")
        cols.discard("created_at"); cols.add("updated_at")
    if "content_hash" not in cols:
        c.execute("ALTER TABLE ai_cache ADD COLUMN content_hash TEXT")


def init():
    os.makedirs(os.path.dirname(os.path.abspath(PATH)) or ".", exist_ok=True)
    with LOCK, conn() as c:
        # сначала миграция старой TG/MAX-таблицы, чтобы индекс SCHEMA не падал
        _migrate_ai_cache(c)
        c.executescript(SCHEMA)
        have = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        cols = {
            "platform": "TEXT DEFAULT 'unknown'",
            "referral_credits": "INTEGER DEFAULT 0",
            "streak_count": "INTEGER DEFAULT 0",
            "streak_best": "INTEGER DEFAULT 0",
            "streak_last": "TEXT",
            "signday_free_used": "INTEGER DEFAULT 0",
            "signday_last": "TEXT",
            "react_stage": "INTEGER DEFAULT 0",
            "week_last": "TEXT",
            "week_free_last": "TEXT",
            "last_active": "INTEGER",
        }
        for name, ddl in cols.items():
            if name not in have:
                c.execute("ALTER TABLE users ADD COLUMN " + name + " " + ddl)
        # Совместимость со СТАРЫМИ схемами ai_cache (если база уже создавалась
        # Telegram-ботом с колонками key/value/created_at или MAX-ботом без
        # content_hash): добавляем недостающие колонки и строим зеркальные
        # индексы, чтобы все три бота читали/писали одну и ту же таблицу.
        try:
            cache_cols = {r["name"] for r in c.execute("PRAGMA table_info(ai_cache)")}
            if "cache_key" not in cache_cols and "key" in cache_cols:
                # старая TG-схема: переименовываем key -> cache_key, created_at -> updated_at
                c.execute("ALTER TABLE ai_cache RENAME COLUMN key TO cache_key")
                if "created_at" in cache_cols and "updated_at" not in cache_cols:
                    c.execute("ALTER TABLE ai_cache RENAME COLUMN created_at TO updated_at")
                cache_cols = {r["name"] for r in c.execute("PRAGMA table_info(ai_cache)")}
            if "content_hash" not in cache_cols:
                c.execute("ALTER TABLE ai_cache ADD COLUMN content_hash TEXT")
            # зеркальный индекс под старый TG-запрос WHERE key=? (если колонка key осталась)
            if "key" in cache_cols:
                c.execute("CREATE INDEX IF NOT EXISTS idx_cache_key_legacy ON ai_cache(key)")
        except sqlite3.OperationalError:
            pass
        try:
            c.execute("CREATE INDEX IF NOT EXISTS idx_cache_content ON ai_cache(content_hash)")
        except sqlite3.OperationalError:
            pass


# ---------- пользователи ----------

def upsert_user(uid, username=None, name=None, ref=None, platform="vk"):
    now = int(time.time())
    with LOCK, conn() as c:
        row = c.execute("SELECT 1 FROM users WHERE user_id=?", (uid,)).fetchone()
        if row:
            c.execute(
                "UPDATE users SET username=COALESCE(?,username), name=COALESCE(?,name),"
                " last_active=?, blocked=0, react_stage=0 WHERE user_id=?",
                (username, name, now, uid),
            )
            return {"created": False, "referred_by": None}
        valid = ref if ref and ref != uid and c.execute(
            "SELECT 1 FROM users WHERE user_id=?", (ref,)
        ).fetchone() else None
        c.execute(
            "INSERT INTO users(user_id,platform,username,name,referred_by,created_at,last_active)"
            " VALUES(?,?,?,?,?,?,?)",
            (uid, platform, username, name, valid, now, now),
        )
        return {"created": True, "referred_by": valid}


def get_user(uid):
    r = conn().execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    return dict(r) if r else None


def set_birth(uid, y, m, d, h, off, lat, lon, city, tz=None, known=True):
    with LOCK, conn() as c:
        c.execute(
            "UPDATE users SET birth_year=?,birth_month=?,birth_day=?,birth_hour=?,"
            "time_known=?,ut_offset=?,lat=?,lon=?,city=?,tz=? WHERE user_id=?",
            (y, m, d, h, 1 if known else 0, off, lat, lon, city, tz, uid),
        )


def birth(uid):
    u = get_user(uid)
    if not u or u["birth_year"] is None:
        return None
    return {
        "year": u["birth_year"], "month": u["birth_month"], "day": u["birth_day"],
        "hour": u["birth_hour"] or 12.0, "time_known": bool(u["time_known"]),
        "ut_offset": u["ut_offset"] or 0, "lat": u["lat"], "lon": u["lon"],
    }


def set_banned(uid, value):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET banned=? WHERE user_id=?", (1 if value else 0, uid))


def delete_user(uid):
    with LOCK, conn() as c:
        for table, col in [("partners", "owner_id"), ("compat_results", "owner_id"),
                           ("unlocks", "user_id"), ("subscriptions", "user_id"),
                           ("feature_daily", "user_id"), ("main_partners", "owner_id")]:
            c.execute("DELETE FROM " + table + " WHERE " + col + "=?", (uid,))
        c.execute("DELETE FROM users WHERE user_id=?", (uid,))


def stats():
    return {
        "users": conn().execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "partners": conn().execute("SELECT COUNT(*) FROM partners").fetchone()[0],
        "by_platform": {r["platform"]: r["n"] for r in conn().execute(
            "SELECT platform, COUNT(*) n FROM users GROUP BY platform")},
    }


def integrity():
    return conn().execute("PRAGMA integrity_check").fetchone()[0]


def backup(folder="backups"):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, "astro-shared-" + time.strftime("%Y%m%d-%H%M%S") + ".db")
    t = sqlite3.connect(p)
    conn().backup(t)
    t.close()
    return p


# ---------- партнёры / совместимость ----------

def add_partner(uid, name, y, m, d, h, off, lat, lon, city, tz=None):
    with LOCK, conn() as c:
        return c.execute(
            "INSERT INTO partners(owner_id,name,birth_year,birth_month,birth_day,"
            "birth_hour,ut_offset,lat,lon,city,tz,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, name, y, m, d, h, off, lat, lon, city, tz, int(time.time())),
        ).lastrowid


def partners(uid):
    return [dict(r) for r in conn().execute(
        "SELECT * FROM partners WHERE owner_id=? ORDER BY id DESC", (uid,))]


def partner(pid):
    r = conn().execute("SELECT * FROM partners WHERE id=?", (pid,)).fetchone()
    return dict(r) if r else None


def partner_birth(p):
    return {"year": p["birth_year"], "month": p["birth_month"], "day": p["birth_day"],
            "hour": p["birth_hour"] or 12, "ut_offset": p["ut_offset"] or 0,
            "lat": p["lat"], "lon": p["lon"], "time_known": True}


def save_compat(uid, pid, name, score):
    with LOCK, conn() as c:
        c.execute("INSERT OR REPLACE INTO compat_results VALUES(?,?,?,?,?)",
                  (uid, pid, name, int(score), int(time.time())))


def compat_top(uid, limit=10):
    return [dict(r) for r in conn().execute(
        "SELECT * FROM compat_results WHERE owner_id=? ORDER BY score DESC,created_at DESC LIMIT ?",
        (uid, limit))]


def set_main_partner(uid, pid):
    with LOCK, conn() as c:
        c.execute("INSERT OR REPLACE INTO main_partners(owner_id,partner_id) VALUES(?,?)", (uid, pid))


def get_main_partner(uid):
    r = conn().execute("SELECT partner_id FROM main_partners WHERE owner_id=?", (uid,)).fetchone()
    return partner(r[0]) if r else None


def set_pending_compat(uid, other):
    with LOCK, conn() as c:
        c.execute("INSERT OR REPLACE INTO pending_compat(user_id,other_id,created_at) VALUES(?,?,?)",
                  (uid, other, int(time.time())))


def pop_pending_compat(uid):
    with LOCK, conn() as c:
        r = c.execute("SELECT other_id FROM pending_compat WHERE user_id=?", (uid,)).fetchone()
        c.execute("DELETE FROM pending_compat WHERE user_id=?", (uid,))
        return int(r[0]) if r else None


def ensure_user_partner(owner, other):
    ou = get_user(other)
    if not ou or ou.get("birth_year") is None:
        return None
    for p in partners(owner):
        if (p["birth_year"] == ou["birth_year"] and p["birth_month"] == ou["birth_month"]
                and p["birth_day"] == ou["birth_day"] and p["name"] == (ou.get("name") or "Друг")):
            return p["id"]
    return add_partner(owner, ou.get("name") or "Друг", ou["birth_year"], ou["birth_month"],
                       ou["birth_day"], ou.get("birth_hour") or 12, ou.get("ut_offset") or 0,
                       ou.get("lat"), ou.get("lon"), ou.get("city"), ou.get("tz"))


# ---------- доступы / подписка ----------

def has_unlock(uid, kind, ref="self"):
    return bool(conn().execute("SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=?",
                               (uid, kind, str(ref))).fetchone())


def grant_unlock(uid, kind, ref="self"):
    with LOCK, conn() as c:
        c.execute("INSERT OR IGNORE INTO unlocks(user_id,kind,ref,created_at) VALUES(?,?,?,?)",
                  (uid, kind, str(ref), int(time.time())))


def _legacy_sub_until(uid):
    """Поддержка старой Telegram-схемы: там подписка лежала в users.sub_until."""
    try:
        r = conn().execute("PRAGMA table_info(users)").fetchall()
        if "sub_until" not in {x["name"] for x in r}:
            return 0
        row = conn().execute("SELECT sub_until FROM users WHERE user_id=?", (uid,)).fetchone()
        return int(row[0] or 0) if row and row[0] else 0
    except Exception:
        return 0


def is_sub(uid):
    now = int(time.time())
    r = conn().execute("SELECT until FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
    if r and int(r[0] or 0) > now:
        return True
    return _legacy_sub_until(uid) > now


def sub_until(uid):
    r = conn().execute("SELECT until FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
    return max(_legacy_sub_until(uid), int(r[0] or 0) if r else 0)


def grant_sub(uid, days=30):
    with LOCK, conn() as c:
        old = c.execute("SELECT until FROM subscriptions WHERE user_id=?", (uid,)).fetchone()
        base = max(int(time.time()), int(old[0]) if old else 0, _legacy_sub_until(uid))
        until = base + int(days) * 86400
        c.execute("INSERT OR REPLACE INTO subscriptions(user_id,until) VALUES(?,?)", (uid, until))
        # синхронизируем со старой TG-колонкой, если она существует
        try:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
            if "sub_until" in cols:
                c.execute("UPDATE users SET sub_until=? WHERE user_id=?", (until, uid))
        except sqlite3.OperationalError:
            pass
        return until


# ---------- общий AI-кэш (гарантия одинакового прогноза) ----------

def cache_get(key):
    r = conn().execute("SELECT value FROM ai_cache WHERE cache_key=?", (key,)).fetchone()
    return r[0] if r else None


def cache_set(key, value, content_hash=None):
    with LOCK, conn() as c:
        c.execute("INSERT OR REPLACE INTO ai_cache(cache_key,value,updated_at,content_hash) VALUES(?,?,?,?)",
                  (key, value, int(time.time()), content_hash))


def cache_get_by_content(content_hash):
    """Найти уже сгенерированный текст по хэшу контента (одинаковый прогноз
    для одного и того же человека/даты независимо от платформы)."""
    if not content_hash:
        return None
    r = conn().execute(
        "SELECT value FROM ai_cache WHERE content_hash=? ORDER BY updated_at DESC LIMIT 1",
        (content_hash,)).fetchone()
    return r[0] if r else None


# ---------- лимиты / стрики / рефералка ----------

def feature_count(uid, feature, day):
    r = conn().execute("SELECT count FROM feature_daily WHERE user_id=? AND feature=? AND day=?",
                       (uid, feature, day)).fetchone()
    return int(r[0]) if r else 0


def use_feature_today(uid, feature, day, limit):
    with LOCK, conn() as c:
        r = c.execute("SELECT count FROM feature_daily WHERE user_id=? AND feature=? AND day=?",
                      (uid, feature, day)).fetchone()
        n = int(r[0]) if r else 0
        if n >= int(limit):
            return False
        c.execute("INSERT INTO feature_daily(user_id,feature,day,count) VALUES(?,?,?,1) "
                  "ON CONFLICT(user_id,feature,day) DO UPDATE SET count=count+1", (uid, feature, day))
        return True


def feature_dec(uid, feature, day):
    with LOCK, conn() as c:
        c.execute("UPDATE feature_daily SET count=MAX(0,count-1) WHERE user_id=? AND feature=? AND day=?",
                  (uid, feature, day))


def touch_streak(uid, today, milestones=(3, 7, 14, 30, 60, 100, 200, 365)):
    import datetime as _dt
    with LOCK, conn() as c:
        u = c.execute("SELECT streak_count,streak_best,streak_last FROM users WHERE user_id=?", (uid,)).fetchone()
        if not u:
            return {"count": 0, "best": 0, "advanced": False, "milestone": 0}
        cnt = int(u["streak_count"] or 0)
        best = int(u["streak_best"] or 0)
        last = u["streak_last"]
        if last == today:
            return {"count": cnt, "best": best, "advanced": False, "milestone": 0}
        yesterday = (_dt.date.fromisoformat(today) - _dt.timedelta(days=1)).isoformat()
        cnt = cnt + 1 if last == yesterday else 1
        best = max(best, cnt)
        c.execute("UPDATE users SET streak_count=?,streak_best=?,streak_last=? WHERE user_id=?",
                  (cnt, best, today, uid))
        return {"count": cnt, "best": best, "advanced": True, "milestone": cnt if cnt in milestones else 0}


def streak_info(uid):
    u = get_user(uid) or {}
    return {"count": int(u.get("streak_count") or 0), "best": int(u.get("streak_best") or 0),
            "last": u.get("streak_last")}


def add_referral_credit(uid, amount=1):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET referral_credits=COALESCE(referral_credits,0)+? WHERE user_id=?",
                  (int(amount), uid))


def referral_credits(uid):
    u = get_user(uid) or {}
    return int(u.get("referral_credits") or 0)


def referrals(uid):
    return conn().execute("SELECT COUNT(*) FROM users WHERE referred_by=?", (uid,)).fetchone()[0]


def top_referrals(limit=10):
    return [dict(r) for r in conn().execute(
        "SELECT user_id,name,username,(SELECT COUNT(*) FROM users x WHERE x.referred_by=users.user_id)"
        " referral_count FROM users ORDER BY referral_count DESC,last_active DESC LIMIT ?", (limit,))]


def spend_credits_for_unlock(uid, kind, ref, cost):
    ref = str(ref)
    cost = int(cost)
    with LOCK, conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM unlocks WHERE user_id=? AND kind=? AND ref=?", (uid, kind, ref)).fetchone():
            return {"ok": False, "reason": "already"}
        cur = c.execute("UPDATE users SET referral_credits=COALESCE(referral_credits,0)-? "
                        "WHERE user_id=? AND COALESCE(referral_credits,0)>=?", (cost, uid, cost))
        if not cur.rowcount:
            return {"ok": False, "reason": "no_credits", "credits": referral_credits(uid)}
        c.execute("INSERT INTO unlocks(user_id,kind,ref,created_at) VALUES(?,?,?,?)",
                  (uid, kind, ref, int(time.time())))
        return {"ok": True, "credits": referral_credits(uid)}


def signday_free_window(uid, days=7):
    u = get_user(uid) or {}
    created = int(u.get("created_at") or 0)
    return bool(created and int(time.time()) < created + int(days) * 86400)


def signday_used_free(uid):
    u = get_user(uid) or {}
    return bool(u.get("signday_free_used"))


def mark_signday_free(uid):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET signday_free_used=1 WHERE user_id=?", (uid,))


def toggle_daily(uid):
    u = get_user(uid)
    v = 0 if u and u["daily_optin"] else 1
    with LOCK, conn() as c:
        c.execute("UPDATE users SET daily_optin=? WHERE user_id=?", (v, uid))
    return bool(v)


def set_daily_optin(uid, value):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET daily_optin=? WHERE user_id=?", (1 if value else 0, uid))


def set_daily_hour(uid, hour):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET daily_hour=? WHERE user_id=?", (int(hour), uid))


def mark_daily(uid, day):
    with LOCK, conn() as c:
        c.execute("INSERT OR IGNORE INTO daily_deliveries(user_id,day) VALUES(?,?)", (uid, day))
        c.execute("UPDATE users SET signday_last=? WHERE user_id=?", (day, uid))


def daily_done(uid, day):
    return bool(conn().execute("SELECT 1 FROM daily_deliveries WHERE user_id=? AND day=?",
                               (uid, day)).fetchone())


def daily_due(hour, default, day, free_days=7, platform=None):
    now = int(time.time())
    cut = now - int(free_days) * 86400
    sql = ("SELECT u.user_id FROM users u WHERE u.daily_optin=1 AND u.birth_year IS NOT NULL"
           " AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0"
           " AND COALESCE(u.daily_hour,?)<=? AND NOT EXISTS(SELECT 1 FROM daily_deliveries d"
           " WHERE d.user_id=u.user_id AND d.day=?)"
           " AND (u.created_at>=? OR EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id"
           " AND k.kind='natal' AND k.ref='self') OR EXISTS(SELECT 1 FROM subscriptions s"
           " WHERE s.user_id=u.user_id AND s.until>?) OR EXISTS(SELECT 1 FROM users r"
           " WHERE r.referred_by=u.user_id))")
    args = [default, hour, day, cut, now]
    if platform:
        sql += " AND u.platform=?"
        args.append(platform)
    rows = conn().execute(sql, args).fetchall()
    return [r[0] for r in rows]


def targets(platform=None):
    if platform:
        return [r[0] for r in conn().execute(
            "SELECT user_id FROM users WHERE blocked=0 AND banned=0 AND platform=?", (platform,))]
    return [r[0] for r in conn().execute(
        "SELECT user_id FROM users WHERE blocked=0 AND banned=0")]


def inactive_users(days, stage, platform=None):
    cutoff = int(time.time()) - int(days) * 86400
    sql = ("SELECT user_id FROM users WHERE birth_year IS NOT NULL AND COALESCE(blocked,0)=0"
           " AND COALESCE(banned,0)=0 AND COALESCE(react_stage,0)< ? AND COALESCE(last_active,0)<=?")
    args = [int(stage), cutoff]
    if platform:
        sql += " AND platform=?"
        args.append(platform)
    return [r[0] for r in conn().execute(sql, args)]


def set_react_stage(uid, stage):
    with LOCK, conn() as c:
        c.execute("UPDATE users SET react_stage=? WHERE user_id=?", (int(stage), uid))


def weekly_paid_users(week, platform=None):
    sql = ("SELECT u.user_id FROM users u WHERE u.birth_year IS NOT NULL AND u.daily_optin=1"
           " AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 AND COALESCE(u.week_last,'')<>?"
           " AND EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self')")
    args = [week]
    if platform:
        sql += " AND u.platform=?"
        args.append(platform)
    return [r[0] for r in conn().execute(sql, args)]


def weekly_free_users(week, limit=500, platform=None):
    since = int(time.time()) - 14 * 86400
    sql = ("SELECT u.user_id FROM users u WHERE u.birth_year IS NOT NULL AND u.daily_optin=1"
           " AND COALESCE(u.blocked,0)=0 AND COALESCE(u.banned,0)=0 AND COALESCE(u.last_active,0)>=?"
           " AND COALESCE(u.week_free_last,'')<>?"
           " AND NOT EXISTS(SELECT 1 FROM unlocks k WHERE k.user_id=u.user_id AND k.kind='natal' AND k.ref='self')")
    args = [since, week]
    if platform:
        sql += " AND u.platform=?"
        args.append(platform)
    sql += " LIMIT ?"
    args.append(int(limit))
    return [r[0] for r in conn().execute(sql, args)]


def set_week_last(uid, week, free=False):
    col = "week_free_last" if free else "week_last"
    with LOCK, conn() as c:
        c.execute("UPDATE users SET " + col + "=? WHERE user_id=?", (week, uid))


# ---------- VK Pay: учёт платежей ----------

def record_vk_payment(payment_id, uid, service, ref, amount, status="pending"):
    with LOCK, conn() as c:
        c.execute("INSERT OR REPLACE INTO vk_payments(payment_id,user_id,service,ref,amount,status,created_at)"
                  " VALUES(?,?,?,?,?,?,?)",
                  (str(payment_id), uid, service, str(ref), int(amount), status, int(time.time())))


def vk_payment_status(payment_id):
    r = conn().execute("SELECT * FROM vk_payments WHERE payment_id=?", (str(payment_id),)).fetchone()
    return dict(r) if r else None
