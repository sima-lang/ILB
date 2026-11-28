#!/bin/bash
echo "=========================================="
echo "Запуск ILB..."
echo "=========================================="

# На маке Python обычно есть, но проверим
if ! command -v python3 &> /dev/null; then
    echo "[ОШИБКА] Python3 не найден!"
    echo "Скачайте с https://www.python.org/downloads/"
    read -p "Нажмите Enter для выхода..."
    exit 1
fi

# Установка библиотек
echo "Проверка библиотек..."
pip3 install -r requirements.txt > /dev/null 2>&1

# Запуск
echo "Запускаю ILB..."
python3 app.py
read -p "Нажмите Enter для выхода..."