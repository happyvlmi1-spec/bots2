@echo off
chcp 65001 >nul
cd /d "%~dp0"
python bot_max.py
if errorlevel 1 (
  echo.
  echo Бот завершился с ошибкой. Скопируйте текст ошибки.
  pause
)
