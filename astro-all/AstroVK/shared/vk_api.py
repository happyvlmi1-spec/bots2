# -*- coding: utf-8 -*-
"""Обёртка над VK Bot Long Poll API + VK Pay.

Методы VK API: docs.messages.getLongPoll / getHistory / send,
account.getBanned (не используем), payments.get (проверка статуса платежа).

VK Pay (способ 2 — «перевод на приложение», самый простой без регистрации
ИСП/эквайринга): бот шлёт клавиатуру с кнопкой action.type="vk_pay", в params
— sum (копейки), description, payload. После оплаты VK присылает событие
message_action с type="pay_service" и transaction_id; статус платежа можно
перепроверить методом payments.get.
"""
import asyncio
import json
import logging
import time

import httpx

log = logging.getLogger("vk_api")

API = "https://api.vk.com/method/"
VERSION = "5.199"


class VkAPIError(RuntimeError):
    pass


class VkAPI:
    def __init__(self, token, group_id, verify_ssl=True):
        self.token = token.strip()
        self.group_id = int(group_id)
        self.client = httpx.AsyncClient(timeout=60, verify=verify_ssl)
        self._server = None
        self._ts = None

    async def close(self):
        await self.client.aclose()

    async def call(self, method, **params):
        params["access_token"] = self.token
        params["v"] = VERSION
        for attempt in range(3):
            try:
                r = await self.client.post(API + method, data=params)
                d = r.json()
            except (httpx.TimeoutException, httpx.TransportError, ValueError):
                if attempt == 2:
                    raise
                await asyncio.sleep(attempt + 1)
                continue
            if "error" in d:
                err = d["error"]
                code = err.get("error_code")
                # 6 — слишком часто; 9 — flood control по ключу метода
                if code in (6, 9) and attempt < 2:
                    await asyncio.sleep(1.1 * (attempt + 1))
                    continue
                raise VkAPIError(f"{method}: {code} {err.get('error_msg')}")
            return d.get("response", {})
        raise VkAPIError(method + ": retries exhausted")

    # ---------- сообщения ----------

    async def send(self, user_id, text="", keyboard=None, attachment=None):
        payload = {"user_id": int(user_id), "random_id": int(time.time() * 1000) % 2**31}
        if text:
            payload["message"] = text[:4096]
        if keyboard:
            payload["keyboard"] = json.dumps(keyboard, ensure_ascii=False)
        if attachment:
            payload["attachment"] = attachment
        return await self.call("messages.send", **payload)

    async def chunks(self, user_id, text, keyboard=None):
        parts, buf = [], ""
        for line in (text or "").splitlines(True):
            if len(buf) + len(line) > 4000 and buf:
                parts.append(buf)
                buf = ""
            while len(line) > 4000:
                parts.append(line[:4000])
                line = line[4000:]
            buf += line
        if buf or not parts:
            parts.append(buf or "…")
        for i, p in enumerate(parts):
            await self.send(user_id, p, keyboard if i == len(parts) - 1 else None)

    async def send_doc(self, user_id, data, title, ext="png", mime="image/png", keyboard=None):
        """Загрузить файл на сервер документов сообщества и отправить."""
        up = await self._upload_server()
        url = up["upload_url"]
        files = {"file": (title + "." + ext, data, mime)}
        r = await self.client.post(url, files=files, timeout=120)
        d = r.json()
        if "error" in d:
            raise VkAPIError("doc upload: %s" % d["error"])
        resp = d["response"]
        att = f"doc{resp['owner_id']}_{resp['id']}"
        return await self.send(user_id, title, keyboard, attachment=att)

    async def _upload_server(self):
        return await self.call("docs.getMessagesUploadServer", type="doc", group_id=self.group_id)

    async def answer_callback(self, event_id, user_id=0, event_data=None):
        params = {"event_id": event_id}
        if user_id:
            params["user_id"] = int(user_id)
        if event_data:
            params["event_data"] = json.dumps(event_data)
        return await self.call("messages.sendMessageEventAnswer", **params)

    # ---------- long poll ----------

    async def _longpoll_server(self):
        if self._server is None:
            d = await self.call("groups.getLongPollServer", group_id=self.group_id)
            self._server = d
            self._ts = d["ts"]
        return self._server

    async def updates(self, wait=25):
        lp = await self._longpoll_server()
        try:
            r = await self.client.get(lp["server"], params={
                "ts": self._ts, "act": "get_events", "wait": wait, "version": "3"}, timeout=wait + 15)
            d = r.json()
        except (httpx.TimeoutException, httpx.TransportError, ValueError):
            return []
        if "failed" in d:
            if d.get("failed") == 3:  # протух ключ/сервер
                self._server = None
            return []
        self._ts = d.get("ts", self._ts)
        return d.get("updates", [])

    # ---------- VK Pay ----------

    async def payment_status(self, transaction_id):
        """Проверить статус платежа VK Pay. status: 0 created, 1 paid, ..."""
        d = await self.call("payments.get", transaction_id=int(transaction_id))
        return d

    async def me(self):
        g = await self.call("groups.getById", group_id=self.group_id)
        try:
            return g["groups"][0].get("screen_name") or str(self.group_id)
        except (KeyError, IndexError):
            return str(self.group_id)


def vk_pay_keyboard(price_rub, payload, app_id):
    """Клавиатура с единственной кнопкой VK Pay (способ 2, перевод на приложение).

    price_rub — цена в рублях (int); VK требует sum в КОПЕЙКАХ.
    app_id — ID приложения VK Pay из настроек сообщества.
    """
    return {
        "one_time": True,
        "buttons": [[{
            "action": {
                "type": "vk_pay",
                "payload": json.dumps({"command": payload}, ensure_ascii=False),
                "hash": "forApp?action=transfer-to-app&from=bot&to=app%s&sum=%d"
                        % (str(app_id).strip(), int(price_rub) * 100),
            },
            "color": "positive",
            "text": "💳 Оплатить %d ₽" % int(price_rub),
        }]],
    }


def text_keyboard(rows, one_time=False):
    """rows: список строк; кнопка = (text, payload) или (text, url, 'link')."""
    out = []
    for row in rows:
        rr = []
        for x in row:
            text, value = x[0], x[1]
            kind = x[2] if len(x) > 2 else "callback"
            if kind == "link":
                rr.append({"action": {"type": "open_link", "label": text, "link": value},
                           "color": "primary"})
            else:
                rr.append({"action": {"type": "callback", "label": text,
                                       "payload": json.dumps({"command": value}, ensure_ascii=False)},
                           "color": "secondary"})
        out.append(rr)
    return {"one_time": bool(one_time), "buttons": out}
