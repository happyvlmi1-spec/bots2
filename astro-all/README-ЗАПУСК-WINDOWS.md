# Астроботы: Telegram + MAX + VK (общая база) + Админка — запуск на Windows

## 0. Что где лежит
- `Astro\Astro\`        — Telegram-бот (bot.py)
- `AstroMX\astro-max-bot\` — MAX-бот (bot_max.py)
- `AstroVK\`             — VK-бот (bot_vk.py), оплата VK Pay
- `AstroAdmin\`          — веб-админка (app.py), http://localhost:8000

## 1. Установка Python
1. Скачайте Python 3.11 с https://www.python.org/downloads/windows/
   ОБЯЗАТЕЛЬНО поставьте галочку "Add python.exe to PATH".
2. Если pip install pyswisseph падает с ошибкой компиляции:
   установите "Build Tools for Visual Studio" (https://visualstudio.microsoft.com/ru/visual-cpp-build-tools/),
   галочка "Desktop development with C++".
   ЛИБО проще: найдите готовый wheel на https://www.lfd.uci.edu/~gohlke/pythonlibs/ (нет?) -> используйте `pip install swisseph`.

## 2. Папка данных
Создайте:  mkdir C:\astro\data
Общая база будет:  C:\astro\data\astro_shared.db

## 3. Виртуальные окружения (по одному на бота)
Откройте cmd в C:\astro:

    cd C:\astro\Astro\Astro
    py -3.11 -m venv ..\venv
    ..\venv\Scripts\pip install -r requirements.txt

    cd C:\astro\AstroMX\astro-max-bot
    py -3.11 -m venv venv
    venv\Scripts\pip install -r requirements.txt

    cd C:\astro\AstroVK
    py -3.11 -m venv venv
    venv\Scripts\pip install -r requirements.txt

    cd C:\astro\AstroAdmin
    py -3.11 -m venv venv
    venv\Scripts\pip install -r requirements.txt

## 4. Настройка .env (ВАЖНО: один путь к базе у всех!)

### Astro\Astro\.env  (Telegram)
    BOT_TOKEN=<токен от @BotFather>
    ADMIN_ID=<ваш telegram id>
    DB_PATH=C:\astro\data\astro_shared.db
    OPENROUTER_API_KEY=<ключ>

### AstroMX\astro-max-bot\.env  (MAX)
    MAX_BOT_TOKEN=<токен>
    MAX_BOT_USERNAME=@ваш_бот
    ADMIN_ID=<id админа>
    DB_PATH=C:\astro\data\astro_shared.db
    PAYMENT_URL=<ссылка оплаты>
    OPENROUTER_API_KEY=<ключ>

### AstroVK\.env  (VK)
    SHARED_DB_PATH=C:\astro\data\astro_shared.db
    VK_GROUP_TOKEN=<ключ сообщества VK>
    VK_GROUP_ID=<id сообщества>
    VK_CONFIRM_SECRET=<длинная случайная строка>
    ADMIN_IDS=<vk id админа>
    OPENROUTER_API_KEY=<ключ>

### AstroAdmin\.env  (админка)
    DB_PATH=C:\astro\data\astro_shared.db
    ADMIN_USER=admin
    ADMIN_PASS=<ваш пароль>
    ADMIN_PORT=8000

Если старые базы уже есть (astrobot.db / astro_max.db) — перенесите данные
скриптом-мерджером из инструкции ЧАТ-ИСТОРИИ перед первым запуском.

## 5. Ручной запуск (для проверки)
Каждый бот — отдельное окно cmd:

    C:\astro\Astro\venv\Scripts\python C:\astro\Astro\Astro\bot.py
    C:\astro\AstroMX\astro-max-bot\venv\Scripts\python bot_max.py   (из папки бота)
    C:\astro\AstroVK\venv\Scripts\python bot_vk.py                   (из папки AstroVK)
    C:\astro\AstroAdmin\venv\Scripts\python app.py                   (из папки AstroAdmin)

Админка: откройте http://localhost:8000 , логин admin / ваш ADMIN_PASS.

## 6. Автозапуск через NSSM (сервисы Windows)
1. Скачайте NSSM: https://nssm.cc/download  (win64), распакуйте nssm.exe в C:\nssm
2. Для каждого бота:

    C:\nssm\nssm install AstroTG "C:\astro\Astro\venv\Scripts\python.exe" "bot.py"
    C:\nssm\nssm set AstroTG AppDirectory "C:\astro\Astro\Astro"
    C:\nssm\nssm install AstroMax "C:\astro\AstroMX\astro-max-bot\venv\Scripts\python.exe" "bot_max.py"
    C:\nssm\nssm set AstroMax AppDirectory "C:\astro\AstroMX\astro-max-bot"
    C:\nssm\nssm install AstroVK "C:\astro\AstroVK\venv\Scripts\python.exe" "bot_vk.py"
    C:\nssm\nssm set AstroVK AppDirectory "C:\astro\AstroVK"
    C:\nssm\nssm install AstroAdmin "C:\astro\AstroAdmin\venv\Scripts\python.exe" "app.py"
    C:\nssm\nssm set AstroAdmin AppDirectory "C:\astro\AstroAdmin"

3. Запуск:  net start AstroTG AstroMax AstroVK AstroAdmin
   Логи:    nssm get AstroTG AppStdout  (или задайте пути логов)

## 7. Открыть админку извне (опционально)
В firewall:
    netsh advfirewall firewall add rule name="AstroAdmin" dir=in action=allow protocol=TCP localport=8000
НЕ открывайте порт 8000 без пароля! Лучше поставьте nginx/caddy с HTTPS.

## 8. Проверка синхронизации
Купите подписку в одном боте -> в админке (вкладка Пользователи) у этого
пользователя sub_until продлится, и в двух других ботах доступ активен.
