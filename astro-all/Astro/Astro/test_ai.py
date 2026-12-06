# -*- coding: utf-8 -*-
"""Проверка ИИ по всем провайдерам (с учётом failover и AI_PROXY).

Запуск:  python test_ai.py
Покажет, какой провайдер работает, а какой нет (и почему).
"""
import asyncio

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

import ai


def _main():
    print("=" * 56)
    print("  ПРОВЕРКА ИИ")
    print("=" * 56)
    print("Провайдеры :", ai.provider_name())
    print("Перв. модель:", ai.AI_MODEL)
    print("Прокси   :", ai.AI_PROXY or "нет")
    print("Включён  :", "да" if ai.enabled() else "НЕТ (работают шаблоны)")
    print("-" * 56)
    ok, detail = asyncio.run(ai.selftest())
    print(detail)
    print("-" * 56)
    if ok:
        print("Реальный запрос...")
        out = asyncio.run(ai.chat("Ты помощник.", "Скажи одним словом: привет",
                                  max_tokens=20))
        print("Ответ:", out)
        print("\n✅ ИИ работает.")
    else:
        print("⚠️  Ни один провайдер не ответил. См. .env.example — РЕШЕНИЕ 1-4.")


if __name__ == "__main__":
    _main()
