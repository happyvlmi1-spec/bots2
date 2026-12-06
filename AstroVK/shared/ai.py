# -*- coding: utf-8 -*-
"""Подключение нейросети (OpenAI-совместимый API) с отказоустойчивостью.

Главные отличия от «один провайдер»:
  • НЕСКОЛЬКО провайдеров с автоматическим переключением (failover):
    если первый недоступен/заблокирован/лимит — берётся следующий.
  • Поддержка ПРОКСИ (AI_PROXY) — решает гео-блокировку (напр. Groq из РФ),
    не перенося весь бот на зарубежный сервер.
  • Работает с любым OpenAI-совместимым API: российские агрегаторы
    (VseGPT, ProxyAPI и т.п.), локальный Ollama/LM Studio, OpenRouter, Gemini.

Настройка через .env (см. .env.example). Минимум — один провайдер:
  AI_API_KEY / AI_BASE_URL / AI_MODEL
Дополнительные резервные провайдеры:
  AI_API_KEY_2 / AI_BASE_URL_2 / AI_MODEL_2  (и _3)
Общий прокси для всех запросов:
  AI_PROXY=http://user:pass@host:port  (или socks5://host:port)
"""
import os
import asyncio
import logging

import prompts

log = logging.getLogger("ai")

AI_PROXY = os.getenv("AI_PROXY", "").strip()
_AI_MAX = int(os.getenv("AI_MAX_CONCURRENCY", "24") or "24")
_AI_SEM = asyncio.Semaphore(_AI_MAX)

# Лёгкие метрики ИИ (для /health): сколько вызовов, доля ошибок, латентность.
# Обновляются без блокировки (GIL делает инкременты достаточно атомарными).
_STATS = {"calls": 0, "ok": 0, "fail": 0, "total_ms": 0.0,
          "last_error": "", "last_error_ts": 0}


def _stat_ok(ms):
    _STATS["calls"] += 1
    _STATS["ok"] += 1
    _STATS["total_ms"] += ms


def _stat_fail(detail):
    _STATS["calls"] += 1
    _STATS["fail"] += 1
    _STATS["last_error"] = str(detail)[:300]
    import time as _t
    _STATS["last_error_ts"] = int(_t.time())


def stats():
    """Сводка метрик ИИ для мониторинга (/health)."""
    calls = _STATS["calls"]
    ok = _STATS["ok"]
    fail = _STATS["fail"]
    avg = (_STATS["total_ms"] / ok) if ok else 0.0
    failpct = (100.0 * fail / calls) if calls else 0.0
    return {"calls": calls, "ok": ok, "fail": fail,
            "fail_pct": round(failpct, 1), "avg_ms": int(avg),
            "last_error": _STATS["last_error"],
            "last_error_ts": _STATS["last_error_ts"]}
_DEFAULT_BASE = "htt" + "ps://" + "api.groq.com/openai/v1"


def _clean_base(url):
    return (url or "").strip().rstrip("/")


def _provider(idx_suffix):
    """Читает один провайдер из .env. idx_suffix: '' | '_2' | '_3'."""
    key = os.getenv("AI_API_KEY" + idx_suffix, "").strip()
    base = _clean_base(os.getenv("AI_BASE_URL" + idx_suffix, ""))
    model = os.getenv("AI_MODEL" + idx_suffix, "").strip()
    if idx_suffix == "":
        base = base or _DEFAULT_BASE
        model = model or "llama-3.3-70b-versatile"
    if not base or not model:
        return None
    # Локальным провайдерам (Ollama/LM Studio) ключ не нужен
    local = ("localhost" in base or "127.0.0.1" in base or "0.0.0.0" in base)
    if not key and not local:
        return None
    return {"key": key or "local", "base": base, "model": model,
            "local": local}


def _providers():
    out = []
    for suf in ("", "_2", "_3"):
        p = _provider(suf)
        if p:
            out.append(p)
    return out


# Первый провайдер — для отображения статуса/модели
AI_BASE_URL = _clean_base(os.getenv("AI_BASE_URL", "")) or _DEFAULT_BASE
AI_MODEL = os.getenv("AI_MODEL", "").strip() or "llama-3.3-70b-versatile"


def enabled():
    return bool(_providers())


def _name_for(base):
    b = base or ""
    if "groq" in b:
        return "Groq"
    if "openrouter" in b:
        return "OpenRouter"
    if "vsegpt" in b:
        return "VseGPT"
    if "proxyapi" in b:
        return "ProxyAPI"
    if "googleapis" in b or "generativelanguage" in b:
        return "Google Gemini"
    if "cerebras" in b:
        return "Cerebras"
    if "localhost" in b or "127.0.0.1" in b:
        return "Локальный (Ollama)"
    if "mistral" in b:
        return "Mistral"
    return "AI"


def provider_name():
    ps = _providers()
    if not ps:
        return _name_for(AI_BASE_URL)
    names = [_name_for(p["base"]) for p in ps]
    # убираем дубли, сохраняя порядок
    seen, uniq = set(), []
    for n in names:
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return " → ".join(uniq)


def _client_kwargs(timeout):
    kwargs = {"timeout": timeout}
    if AI_PROXY:
        # httpx>=0.26 — 'proxy'; более старые — 'proxies'
        kwargs["proxy"] = AI_PROXY
    return kwargs


async def _new_client(timeout):
    import httpx
    try:
        return httpx.AsyncClient(**_client_kwargs(timeout))
    except TypeError:
        # старый httpx без параметра 'proxy'
        kwargs = {"timeout": timeout}
        if AI_PROXY:
            kwargs["proxies"] = AI_PROXY
        return httpx.AsyncClient(**kwargs)


_SHARED_CLIENT = None
_SHARED_CLIENT_LOCK = asyncio.Lock()


async def _get_client():
    """Общий keep-alive AsyncClient на всё приложение — быстрее и меньше нагрузка."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is not None:
        return _SHARED_CLIENT
    async with _SHARED_CLIENT_LOCK:
        if _SHARED_CLIENT is None:
            _SHARED_CLIENT = await _new_client(90)
    return _SHARED_CLIENT


async def aclose_client():
    """Аккуратно закрыть общий клиент (на shutdown)."""
    global _SHARED_CLIENT
    if _SHARED_CLIENT is not None:
        try:
            await _SHARED_CLIENT.aclose()
        except Exception:
            pass
        _SHARED_CLIENT = None


# Бесплатные модели OpenRouter могут менять slug / становиться платными.
# Если модель из .env вернула 404/400 — по очереди пробуем эти.
_OPENROUTER_FREE_FALLBACKS = [
    "deepseek/deepseek-chat-v3-0324:free",
    "deepseek/deepseek-r1-0528:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "google/gemini-2.0-flash-exp:free",
    "qwen/qwen-2.5-72b-instruct:free",
    "mistralai/mistral-small-3.2-24b-instruct:free",
]


async def _one_call(p, system, user, max_tokens, temperature, model=None):
    """Один запрос к конкретному провайдеру. (text|None, retry_next: bool)."""
    url = p["base"] + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if p["key"] and p["key"] != "local":
        headers["Authorization"] = "Bearer " + p["key"]
    payload = {
        "model": model or p["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    import time as _t
    _t0 = _t.time()
    try:
        async with _AI_SEM:
            cl = await _get_client()
            r = await cl.post(url, headers=headers, json=payload, timeout=90)
        if r.status_code >= 400:
            log.error("AI[%s] HTTP %s: %s", _name_for(p["base"]),
                      r.status_code, r.text[:200])
            _stat_fail(_name_for(p["base"]) + " HTTP " + str(r.status_code) +
                       ": " + r.text[:120])
            return None, True  # пробуем следующего провайдера
        data = r.json()
        text = data["choices"][0]["message"]["content"].strip()
        _stat_ok((_t.time() - _t0) * 1000.0)
        return (text or None), (text == "")
    except Exception as e:
        log.error("AI[%s] request failed: %s", _name_for(p["base"]), e)
        _stat_fail(_name_for(p["base"]) + ": " + str(e))
        return None, True


async def chat(system, user, max_tokens=2600, temperature=0.85):
    """Запрос с автопереключением между провайдерами. Текст или None."""
    providers = _providers()
    if not providers:
        return None
    for p in providers:
        text, _retry = await _one_call(p, system, user, max_tokens, temperature)
        if text:
            return text
        # OpenRouter: модель могла стать платной/исчезнуть (404) —
        # автоматически пробуем бесплатные альтернативы, чтобы ИИ не падал.
        if "openrouter" in (p["base"] or "").lower():
            for alt in _OPENROUTER_FREE_FALLBACKS:
                if alt == p["model"]:
                    continue
                text, _ = await _one_call(
                    p, system, user, max_tokens, temperature, model=alt)
                if text:
                    log.info("AI[OpenRouter] fallback model worked: %s", alt)
                    return text
    return None


# ---------- дешёвый канал (только для коротких массовых задач) ----------
# Ежедневное «послание дня» рассылается массово и генерится КАЖДОМУ
# юзеру КАЖДЫЙ день — для этой короткой задачи дорогая модель не нужна.
# По умолчанию — Gemini 2.0 Flash через OpenRouter (в ~34 раза дешевле Sonnet).
# Настройка в .env:  AI_CHEAP_KEY / AI_CHEAP_MODEL / AI_CHEAP_BASE_URL
# Если AI_CHEAP_KEY не задан — дешёвый канал отключён; рассылки и бесплатные AI-фичи не откатываются на дорогую модель.
_CHEAP_DEFAULT_BASE = "htt" + "ps://" + "openrouter.ai/api/v1"
_CHEAP_DEFAULT_MODEL = "google/gemini-2.0-flash-001"


def _cheap_provider():
    """Провайдер дешёвой модели для послания дня. None, если не настроен."""
    key = os.getenv("AI_CHEAP_KEY", "").strip()
    if not key:
        return None
    base = _clean_base(os.getenv("AI_CHEAP_BASE_URL", "")) or _CHEAP_DEFAULT_BASE
    model = os.getenv("AI_CHEAP_MODEL", "").strip() or _CHEAP_DEFAULT_MODEL
    return {"key": key, "base": base, "model": model, "local": False}


def cheap_enabled():
    return _cheap_provider() is not None


async def chat_cheap(system, user, max_tokens=2600, temperature=0.85):
    """Дешёвая модель (Gemini 2.0 Flash и т.п.) ТОЛЬКО для послания дня.

    НИКОГДА не откатывается на дорогую основную модель: послание дня —
    массовая ежедневная рассылка, и жечь на ней Sonnet недопустимо. Если
    дешёвая модель не настроена/недоступна — пишем в лог и возвращаем None;
    рассылка «догонит» юзеров позже, когда модель поднимется (см. daily_job).
    """
    p = _cheap_provider()
    if not p:
        log.warning(
            "AI[cheap] НЕ настроен (AI_CHEAP_KEY пуст) — послание дня НЕ "
            "отправлено. Дорогую модель НЕ используем; рассылка догонит "
            "юзеров автоматически, когда дешёвая модель станет доступна.")
        return None
    text, _retry = await _one_call(p, system, user, max_tokens, temperature)
    if text:
        return text
    # дешёвый OpenRouter-slug мог исчезнуть/стать платным — пробуем другие
    # ДЕШЁВЫЕ/бесплатные модели (но НИКОГДА не дорогую основную chat()).
    if "openrouter" in (p["base"] or "").lower():
        for alt in _OPENROUTER_FREE_FALLBACKS:
            if alt == p["model"]:
                continue
            text, _ = await _one_call(
                p, system, user, max_tokens, temperature, model=alt)
            if text:
                return text
    log.warning(
        "AI[cheap] недоступен — послание дня НЕ отправлено. На дорогую "
        "модель НЕ откатываемся; догоним юзеров на следующем часовом "
        "тике, когда модель встанет.")
    return None


# ---------- промпты ----------

_ASTRO_SYSTEM = (
    prompts.get("SYSTEM")
)


def _facts_to_prompt(facts, kind):
    return prompts.facts_prompt(facts, kind)


async def synastry_reading(facts, name_a, name_b):
    task = (
        prompts.get("SYNASTRY", name_a=name_a, name_b=name_b)
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=2600)
    if not out:
        return None
    return _split_sections(out)


async def daily_reading(facts):
    task = (
        prompts.get("DAILY")
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                     max_tokens=900, temperature=0.9)
    return out


def _split_sections(text, limit=3900):
    """Режет по '---' на секции, потом по длине под лимит Telegram."""
    raw = [s.strip() for s in text.split("---")]
    parts = [s for s in raw if s]
    out = []
    for p in parts:
        if len(p) <= limit:
            out.append(p)
            continue
        buf = ""
        for line in p.split("\n"):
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
    for c in (out or [text]):
        while len(c) > limit:
            final.append(c[:limit])
            c = c[limit:]
        if c:
            final.append(c)
    return final or [text[:limit]]


# ---------- дополнительные режимы ----------

async def week_reading(facts):
    """Прогноз на неделю."""
    task = (
        prompts.get("WEEK")
    )
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=1600)
    if not out:
        return None
    return _split_sections(out)


async def transit_reading(facts):
    """Разбор личных транзитов на сегодня."""
    task = (
        prompts.get("TRANSIT")
    )
    return await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=900)


async def numerology_reading(facts):
    """Разбор числа жизненного пути."""
    sys = (prompts.get("SYSTEM_NUMEROLOGY"))
    task = (prompts.get("NUMEROLOGY"))
    return await chat(sys, facts + "\n\n" + task, max_tokens=700)


async def sphere_reading(facts, sphere):
    """Глубокий разбор отдельной сферы жизни по натальной карте."""
    titles = {
        "love": "любовь и отношения",
        "money": "деньги и финансы",
        "work": "карьера и работа",
        "health": "здоровье и энергия",
    }
    hints = {
        "love": "Венера, Луна, Марс, 5-й и 7-й дома",
        "money": "Венера, Юпитер, Сатурн, 2-й и 8-й дома",
        "work": "Солнце, Сатурн, Марс, 6-й и 10-й дома",
        "health": "Солнце, Луна, Марс, 1-й и 6-й дома",
    }
    t = titles.get(sphere, "жизнь")
    h = hints.get(sphere, "ключевые планеты")
    task = (
        prompts.get("SPHERE", sphere_title=t, sphere_hint=h)
    )
    return await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=1100)


async def selftest():
    """Живая проверка ИИ по всем провайдерам. (ok, detail)."""
    providers = _providers()
    if not providers:
        return False, ("Ни один провайдер не настроен. Добавь AI_API_KEY в .env — "
                       "ИИ выключен, работают шаблоны.")
    details = []
    any_ok = False
    for p in providers:
        nm = _name_for(p["base"])
        url = p["base"] + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if p["key"] and p["key"] != "local":
            headers["Authorization"] = "Bearer " + p["key"]
        payload = {"model": p["model"],
                   "messages": [{"role": "user", "content": "ping"}],
                   "max_tokens": 5}
        try:
            cl = await _get_client()
            r = await cl.post(url, headers=headers, json=payload, timeout=30)
            if r.status_code == 200:
                any_ok = True
                details.append("✅ " + nm + " — работает")
            elif r.status_code in (401, 403):
                details.append("❌ " + nm + " — ключ отклонён (HTTP " + str(r.status_code) + ")")
            elif r.status_code == 404:
                details.append("❌ " + nm + " — модель/URL не найдены (404)")
            elif r.status_code == 429:
                details.append("⚠️ " + nm + " — лимит запросов (429)")
            else:
                details.append("❌ " + nm + " — HTTP " + str(r.status_code))
        except Exception as e:
            details.append("❌ " + nm + " — нет соединения: " + str(e)[:120])
    tail = ""
    if not any_ok:
        tail = ("\n\nСовет: если всё падает из-за гео-блока — укажи AI_PROXY или "
                "возьми российский агрегатор (VseGPT/ProxyAPI) или локальный Ollama.")
    return any_ok, "\n".join(details) + tail


# ===========================================================================
# ДЕТАЛЬНЫЙ РАЗБОР ПО ЧАСТЯМ (override natal_reading)
# Каждый элемент карты — ОТДЕЛЬНЫЙ запрос к ИИ с учётом всей карты.
# Это даёт в разы больше текста и глубины, чем один общий запрос.
# ===========================================================================

_NATAL_FOCI = prompts.natal_foci()

_FOCUS_TAIL = (
    prompts.get("NATAL_FOCUS_TAIL")
)


async def natal_reading(facts, on_progress=None):
    """Детальный разбор ПО ЧАСТЯМ: отдельный запрос на каждый элемент.

    on_progress(idx, total, label) — необязательный async-коллбэк для прогресса.
    Возвращает список секций (много сообщений) или None.
    """
    if not enabled():
        return None
    total = len(_NATAL_FOCI)
    sections = []
    # АУДИТ-ФИКС 1.11: общий дедлайн на весь разбор (до 13 вызовов).
    try:
        async with asyncio.timeout(180):
            for idx, (label, instr) in enumerate(_NATAL_FOCI):
                if on_progress:
                    try:
                        await on_progress(idx, total, label)
                    except Exception:
                        pass
                task = prompts.get("NATAL", instruction=instr, tail=_FOCUS_TAIL, label=label)
                out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                                 max_tokens=1500, temperature=0.85)
                if out and out.strip():
                    sections.append(label + "\n\n" + out.strip()
                                    if not out.strip().startswith(label) else out.strip())
    except (asyncio.TimeoutError, TimeoutError):
        log.warning("natal_reading: общий дедлайн 180с — отдаём %d готовых секций", len(sections))
    if not sections:
        return None
    res = []
    for s in sections:
        res.extend(_split_sections(s))
    return res


async def personality_phrase(facts):
    """Одна ёмкая фраза, описывающая личность (для карточки)."""
    task = (
        prompts.get("PERSONALITY_PHRASE")
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                     max_tokens=80, temperature=0.9)
    return _one_line(out)


async def daily_headline(facts):
    """Главная мысль дня — одно сильное предложение (для карточки)."""
    task = (
        prompts.get("DAILY_HEADLINE")
    )
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=70, temperature=0.9)
    return _one_line(out)


def _one_line(s):
    if not s:
        return ""
    line = s.strip().splitlines()[0].strip()
    return line.strip(' "\u00ab»\'`*\u2014-').strip()


async def day_message(facts):
    """Тёплое персональное «послание дня» (2-4 предложения)."""
    task = (prompts.get("DAY_MESSAGE"))
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=340, temperature=0.92)
    return (out or "").strip()


async def solar_reading(facts):
    """Полный разбор солярной карты (Solar Return) на год."""
    task = (
        prompts.get("SOLAR")
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=2600)
    if not out:
        return None
    return _split_sections(out)


async def compat_spheres_reading(facts, name_a, name_b):
    """Разбор совместимости по сферам: любовь / секс / быт / деньги."""
    task = (
        prompts.get("COMPAT_SPHERES", name_a=name_a, name_b=name_b)
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=2600)
    if not out:
        return None
    return _split_sections(out)


async def natal_overview(facts):
    """«Общее»: целостный портрет — самое важное со ВСЕХ сфер сразу."""
    task = (
        prompts.get("NATAL_OVERVIEW")
    )
    return await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=1500)


_NATAL_GROUPS = prompts.natal_groups()


async def natal_group(facts, key):
    """Тематический разбор натала по объединённой сфере — выдаём по запросу."""
    g = _NATAL_GROUPS.get(key)
    if not g:
        return None
    title, hint, focus = g
    task = (
        prompts.get("NATAL_GROUP", title=title, hint=hint, focus=focus)
    )
    return await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=1200)


def _parse_compat(text):
    """Достаём из ответа ИИ его честный общий % и секции разбора."""
    import re
    overall = None
    m = re.search(r"ИТОГ\s*[:\uff1a]?\s*(\d{1,3})", text)
    if m:
        try:
            overall = max(0, min(100, int(m.group(1))))
        except Exception:
            overall = None
    # убираем служебную строку 'ИТОГ: N%' из тела разбора
    body = re.sub(r"(?m)^\s*ИТОГ\s*[:\uff1a]?\s*\d{1,3}\s*%?.*$", "", text, count=1)
    sections = _split_sections(body.strip())
    return overall, sections


def compat_from_cache(raw):
    """Разбор пары из кэша (raw — сохранённый ответ ИИ)."""
    if not raw:
        return None
    overall, sections = _parse_compat(raw)
    return {"overall": overall, "sections": sections, "raw": raw}


async def compat_full_reading(facts, name_a, name_b):
    """Детальный платный разбор: ИИ САМ честно оценивает % совместимости
    (на основе реальных аспектов) и разбирает по 4 сферам."""
    task = (
        prompts.get("COMPAT_FULL", name_a=name_a, name_b=name_b)
    )
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=3200)
    if not out:
        return None
    overall, sections = _parse_compat(out)
    return {"overall": overall, "sections": sections, "raw": out}


# ---------------------------------------------------------------------------
# Подписка ASTRO: базовое vs расширенное послание дня, личные вопросы
# по карте (хорар/электив) и прогноз по отношениям с основным партнёром.
# ---------------------------------------------------------------------------
async def day_brief(facts):
    """Базовое (бесплатное) послание дня — короткий совет СТРОГО по транзитам."""
    task = (prompts.get("DAY_BRIEF"))
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=180, temperature=0.92)
    return (out or "").strip()


async def day_extended(facts):
    """Расширенное послание дня (подписка ASTRO): лунный календарь + транзиты."""
    task = (prompts.get("DAY_EXTENDED"))
    out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=1100)
    return (out or "").strip()


async def personality_card_bits(facts):
    """AI-выжимка для карты личности. Без шаблонов: только по фактам натальной карты.

    Возвращает dict с короткими полями, уже ограниченными под карточку:
    archetype <= 32 символа, gift/shadow <= 92, essence <= 120.
    """
    task = (
        prompts.get("PERSONALITY_CARD_BITS")
    )
    # Бесплатная карта личности идёт только через дешёвый канал.
    # Если AI_CHEAP_KEY не настроен — не откатываемся на дорогую модель.
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=420, temperature=0.72)
    if not out:
        return None
    import json as _json
    import re as _re
    raw = out.strip()
    # На случай если модель обернула JSON в текст/код — вырезаем первый объект.
    m = _re.search(r"\{.*\}", raw, _re.S)
    if m:
        raw = m.group(0)
    try:
        data = _json.loads(raw)
    except Exception:
        return None
    def clean(v, limit):
        v = str(v or "").strip().replace("\n", " ")
        v = _re.sub(r"\s+", " ", v)
        if len(v) > limit:
            v = v[:limit - 1].rstrip(" ,.;:—-") + "…"
        return v
    res = {
        "archetype": clean(data.get("archetype"), 26),
        "gift": clean(data.get("gift"), 78),
        "shadow": clean(data.get("shadow"), 78),
        "essence": clean(data.get("essence"), 96),
    }
    if not (res["archetype"] and res["gift"] and res["shadow"]):
        return None
    return res


async def weekly_free_digest(facts):
    """Персональный недельный дайджест для бесплатных пользователей на дешёвой модели."""
    task = (
        prompts.get("WEEKLY_FREE_DIGEST")
    )
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=420, temperature=0.9)
    return (out or "").strip()


async def ask_answer(question, facts):
    """Личный вопрос по натальной карте + выбор дат (хорар/электив)."""
    # АУДИТ-ФИКС 1.11: ограничиваем длину вопроса (токен-бюджет + анти-инъекция).
    _q = (question or "").strip()[:500]
    task = (prompts.get("ASK_ANSWER", question=_q))
    return await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=900)


async def partner_day(facts, name, extended=False):
    """Прогноз по отношениям с основным партнёром на сегодня."""
    if extended:
        task = (prompts.get("PARTNER_DAY_EXTENDED", partner=name or "партнёром"))
        out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task), max_tokens=600)
        return (out or "").strip()
    task = (prompts.get("PARTNER_DAY_SHORT", partner=name or "партнёром"))
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=140, temperature=0.92)
    return (out or "").strip()


# ---------------------------------------------------------------------------
# Завлекающие тизеры (показываются БЕСПЛАТНО до покупки). Без шаблонных
# заготовок: если ИИ недоступен — возвращаем пусто, и бот покажет только
# факты-положения планет + продающую кнопку.
# ---------------------------------------------------------------------------
async def natal_teaser(facts):
    """Короткий завлекающий тизер по натальной карте (~200 токенов)."""
    task = (prompts.get("NATAL_TEASER"))
    # Тизер показывается БЕСПЛАТНО (до покупки) — гоним на ДЕШЁВОЙ модели (Gemini).
    # На дорогую откатываемся ТОЛЬКО если дешёвая не настроена/упала — чтобы
    # не терять продающий тизер и конверсию, но и не жечь Sonnet на бесплатниках.
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=260, temperature=0.9)
    if not out and enabled():
        out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                         max_tokens=260, temperature=0.9)
    return (out or "").strip()


async def compat_teaser(facts, name_a, name_b):
    """Короткий завлекающий тизер совместимости (~200 токенов), без жаргона."""
    task = (prompts.get("COMPAT_TEASER", name_a=name_a or "вы", name_b=name_b or "партнёр"))
    # Тизер совместимости показывается БЕСПЛАТНО — на ДЕШЁВОЙ модели (Gemini).
    # Откат на дорогую только если дешёвая недоступна.
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                           max_tokens=260, temperature=0.9)
    if not out and enabled():
        out = await chat(_ASTRO_SYSTEM, _facts_to_prompt(facts, task),
                         max_tokens=260, temperature=0.9)
    return (out or "").strip()


async def tool_advice(context):
    """Короткий живой совет для бесплатных инструментов (Луна/ретро), ~120 токенов."""
    task = (prompts.get("TOOL_ADVICE"))
    out = await chat_cheap(_ASTRO_SYSTEM, _facts_to_prompt(context, task),
                     max_tokens=140, temperature=0.92)
    return (out or "").strip()


# ---------- общий кэш для всех платформ (TG / MAX / VK) ----------

def content_hash(kind, facts):
    """Хэш «задача + фактические данные карты (+день)». Одинаковый для одного
    и того же человека на любой платформе — значит прогноз будет тот же."""
    import hashlib, datetime as _dt
    day = _dt.date.today().isoformat()
    raw = f"{kind}|{day}|{(facts or '').strip()}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


async def cached_generate(key, facts, generator, kind=None):
    """Сначала общий кэш по ключу, затем по content_hash (другая платформа уже
    сгенерировала этот прогноз), иначе генерируем и сохраняем с хэшем."""
    import db
    found = db.cache_get(key)
    if found:
        return found
    ch = None
    if kind is not None and facts:
        ch = content_hash(kind, facts)
        found = db.cache_get_by_content(ch)
        if found:
            db.cache_set(key, found, ch)
            return found
    out = await generator()
    if out:
        raw = out if isinstance(out, str) else __import__('json').dumps(out, ensure_ascii=False)
        db.cache_set(key, raw, ch)
    return out
