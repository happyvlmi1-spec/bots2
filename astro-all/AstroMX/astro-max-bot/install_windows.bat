@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Устанавливаю зависимости ASTRO для MAX...
python -m pip install --upgrade pip
if errorlevel 1 goto error
python -m pip install -r requirements.txt
if errorlevel 1 goto error
if not exist .env copy .env.example .env >nul
echo.
echo Готово. Откройте файл .env и заполните MAX_BOT_TOKEN, MAX_BOT_USERNAME и ADMIN_ID.
echo После этого запустите start_windows.bat
pause
exit /b 0
:error
echo.
echo Ошибка установки. Проверьте интернет и установку Python.
pause
exit /b 1
