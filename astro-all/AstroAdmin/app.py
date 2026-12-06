# -*- coding: utf-8 -*-
"""
AstroAdmin — веб-админка для трёх ботов (Telegram / MAX / VK) на общей SQLite базе.

Запуск (Windows):
    py -3.11 -m venv venv
    venv\\Scripts\\activate
    pip install -r requirements.txt
    copy .env.example .env   (и отредактируйте)
    python app.py

Откроется на http://localhost:8000
"""
import os
import sys
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

try:
    from fastapi import FastAPI, Depends, HTTPException, Query, Request
    from fastapi.security import HTTPBasic, HTTPBasicCredentials
    from fastapi.responses import HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles
except ImportError:
    print("Не хватает зависимостей. Выполните:  pip install -r requirements.txt")
    sys.exit(1)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------- .env ----------
def load_env():
    p = os.path.join(BASE_DIR, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

load_env()

DB_PATH = os.environ.get("DB_PATH", r"C:\astro\data\astro_shared.db")
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ADMIN_PASS", "")
PORT = int(os.environ.get("ADMIN_PORT", "8000"))

if not ADMIN_PASS:
    ADMIN_PASS = secrets.token_urlsafe(8)
    print("=" * 60)
    print(f"  ADMIN_PASS не задан в .env — временный пароль: {ADMIN_PASS}")
    print("  (логин: admin). Задайте свой в .env и перезапустите.")
    print("=" * 60)

app = FastAPI(title="AstroAdmin")
security = HTTPBasic()


def get_db():
    if not os.path.exists(DB_PATH):
        raise HTTPException(500, f"База не найдена: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def check_auth(credentials: HTTPBasicCredentials = Depends(security)):
    ok_u = secrets.compare_digest(credentials.username.encode(), ADMIN_USER.encode())
    ok_p = secrets.compare_digest(credentials.password.encode(), ADMIN_PASS.encode())
    if not (ok_u and ok_p):
        raise HTTPException(401, detail="Неверный логин/пароль",
                           headers={"WWW-Authenticate": "Basic"})
    return credentials.username


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def cols(conn, table):
    if not table_exists(conn, table):
        return set()
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


# ---------- Дашборд ----------
@app.get("/api/dashboard")
def dashboard(user=Depends(check_auth)):
    conn = get_db()
    out = {"generated_at": datetime.now(timezone.utc).isoformat()}

    # пользователи по платформам
    if table_exists(conn, "users"):
        c = cols(conn, "users")
        plat_col = "platform" if "platform" in c else None
        if plat_col:
            out["users_by_platform"] = {
                r[plat_col] or "?": r["n"] for r in conn.execute(
                    f"SELECT {plat_col}, COUNT(*) n FROM users GROUP BY 1")}
        else:
            out["users_by_platform"] = {"legacy": conn.execute(
                "SELECT COUNT(*) n FROM users").fetchone()["n"]}
        out["users_total"] = conn.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        created = next((x for x in ("created_at", "created", "first_seen", "reg_date") if x in c), None)
        if created:
            for days in (7, 30):
                since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
                out[f"users_new_{days}d"] = conn.execute(
                    f"SELECT COUNT(*) n FROM users WHERE {created} >= ?", (since,)
                ).fetchone()["n"]
        # подписки
        subcol = next((x for x in ("sub_until", "subscription_until", "premium_until") if x in c), None)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if subcol:
            out["subs_active"] = conn.execute(
                f"SELECT COUNT(*) n FROM users WHERE {subcol} > ?", (now,)).fetchone()["n"]
            soon = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
            out["subs_expiring_3d"] = conn.execute(
                f"SELECT COUNT(*) n FROM users WHERE {subcol} BETWEEN ? AND ?", (now, soon)).fetchone()["n"]
        banned = "banned" if "banned" in c else None
        if banned:
            out["banned"] = conn.execute(
                f"SELECT COUNT(*) n FROM users WHERE {banned}=1").fetchone()["n"]

    # оплаты: tg stars / vk / max / unlocks
    revenue = {}
    if table_exists(conn, "vk_payments"):
        rows = conn.execute(
            "SELECT status, COUNT(*) n, COALESCE(SUM(amount),0) s FROM vk_payments GROUP BY status"
        ).fetchall()
        revenue["vk"] = {r["status"]: {"count": r["n"], "sum": r["s"]} for r in rows}
    if table_exists(conn, "payments"):
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) n, COALESCE(SUM(amount),0) s FROM payments GROUP BY status"
            ).fetchall()
            revenue["tg"] = {r["status"]: {"count": r["n"], "sum": r["s"]} for r in rows}
        except Exception:
            pass
    if table_exists(conn, "unlocks"):
        try:
            r = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(price),0) s FROM unlocks").fetchone()
            revenue["unlocks"] = {"count": r["n"], "sum": r["s"]}
        except Exception:
            pass
    out["revenue"] = revenue

    # ai_cache
    if table_exists(conn, "ai_cache"):
        r = conn.execute("SELECT COUNT(*) n FROM ai_cache").fetchone()
        out["ai_cache_rows"] = r["n"]

    # баланс/звёзды
    if table_exists(conn, "users"):
        c = cols(conn, "users")
        bal = next((x for x in ("balance", "stars", "wallet") if x in c), None)
        if bal:
            r = conn.execute(f"SELECT COALESCE(SUM({bal}),0) s FROM users").fetchone()
            out["total_balance"] = r["s"]

    # рефералы
    if table_exists(conn, "partners"):
        out["partners"] = conn.execute("SELECT COUNT(*) n FROM partners").fetchone()["n"]

    # размер базы
    out["db_size_mb"] = round(os.path.getsize(DB_PATH) / 1048576, 2)
    conn.close()
    return out


# ---------- Пользователи ----------
@app.get("/api/users")
def users_list(q: str = "", platform: str = "", limit: int = 100, offset: int = 0,
               user=Depends(check_auth)):
    conn = get_db()
    if not table_exists(conn, "users"):
        conn.close()
        return {"items": [], "total": 0}
    where, args = [], []
    if q:
        like = f"%{q}%"
        where.append("(CAST(id AS TEXT) LIKE ? OR username LIKE ? OR name LIKE ?)")
        args += [like, like, like]
    if platform:
        where.append("platform = ?")
        args.append(platform)
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) n FROM users {wsql}", args).fetchone()["n"]
    rows = conn.execute(
        f"SELECT * FROM users {wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
        args + [min(limit, 500), offset]).fetchall()
    conn.close()
    return {"items": [dict(r) for r in rows], "total": total}


@app.post("/api/users/{uid}/extend")
def extend(uid: int, days: int = Query(30), user=Depends(check_auth)):
    conn = get_db()
    c = cols(conn, "users")
    subcol = next((x for x in ("sub_until", "subscription_until", "premium_until") if x in c), None)
    if not subcol:
        conn.close()
        raise HTTPException(400, "В таблице users нет колонки подписки")
    cur = conn.execute(f"SELECT {subcol} v FROM users WHERE id=?", (uid,)).fetchone()
    if not cur:
        conn.close()
        raise HTTPException(404, "Пользователь не найден")
    base = datetime.now(timezone.utc)
    try:
        old = datetime.fromisoformat(str(cur["v"])[:19])
        if old > base:
            base = old
    except Exception:
        pass
    new = (base + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(f"UPDATE users SET {subcol}=? WHERE id=?", (new, uid))
    conn.commit()
    conn.close()
    return {"ok": True, "user_id": uid, "sub_until": new, "days_added": days}


@app.post("/api/users/{uid}/cancel")
def cancel_sub(uid: int, user=Depends(check_auth)):
    conn = get_db()
    c = cols(conn, "users")
    subcol = next((x for x in ("sub_until", "subscription_until", "premium_until") if x in c), None)
    if subcol:
        conn.execute(f"UPDATE users SET {subcol}='1970-01-01 00:00:00' WHERE id=?", (uid,))
        conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/users/{uid}/ban")
def ban(uid: int, on: int = Query(1), user=Depends(check_auth)):
    conn = get_db()
    if "banned" in cols(conn, "users"):
        conn.execute("UPDATE users SET banned=? WHERE id=?", (1 if on else 0, uid))
        conn.commit()
    conn.close()
    return {"ok": True, "banned": bool(on)}


# ---------- Оплаты ----------
@app.get("/api/payments")
def payments(user=Depends(check_auth)):
    conn = get_db()
    out = {"vk": [], "tg": [], "unlocks": []}
    if table_exists(conn, "vk_payments"):
        out["vk"] = [dict(r) for r in conn.execute(
            "SELECT * FROM vk_payments ORDER BY rowid DESC LIMIT 300").fetchall()]
    if table_exists(conn, "payments"):
        try:
            out["tg"] = [dict(r) for r in conn.execute(
                "SELECT * FROM payments ORDER BY rowid DESC LIMIT 300").fetchall()]
        except Exception:
            pass
    if table_exists(conn, "unlocks"):
        out["unlocks"] = [dict(r) for r in conn.execute(
            "SELECT * FROM unlocks ORDER BY rowid DESC LIMIT 300").fetchall()]
    conn.close()
    return out


# ---------- AI кэш ----------
@app.get("/api/cache")
def cache(limit: int = 100, user=Depends(check_auth)):
    conn = get_db()
    items = []
    if table_exists(conn, "ai_cache"):
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM ai_cache ORDER BY rowid DESC LIMIT ?",
            (min(limit, 300),)).fetchall()]
        for it in items:
            if "content" in it and it["content"] and len(str(it["content"])) > 200:
                it["content"] = str(it["content"])[:200] + "…"
    conn.close()
    return {"items": items}


# ---------- UI ----------
@app.get("/", response_class=HTMLResponse)
def index():
    p = os.path.join(BASE_DIR, "static", "index.html")
    return open(p, encoding="utf-8").read()


if __name__ == "__main__":
    import uvicorn
    print(f"AstroAdmin: http://0.0.0.0:{PORT}  (логин: {ADMIN_USER})")
    print(f"База: {DB_PATH}")
    uvicorn.run(app, host="0.0.0.0", port=PORT)
