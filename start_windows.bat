@echo off
chcp 65001 >nul
title ILB - Учет для бизнеса
echo ==========================================
echo Запуск ILB...
echo ==========================================

:: Проверка Python
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ОШИБКА] У вас не установлен Python!
    echo Скачайте его с https://www.python.org/downloads/
    echo При установке ОБЯЗАТЕЛЬНО поставьте галочку "Add Python to PATH"
    pause
    exit /b
)

:: Установка библиотек (если еще не стоят)
echo Проверка библиотек...
pip install -r requirements.txt >nul 2>&1

:: Запуск
echo Запускаю ILB...
python app.py
pause