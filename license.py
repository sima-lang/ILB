import hashlib
import os
import platform

# СЕКРЕТНЫЙ КОД (никому не показывай, это твой пароль от кассы)
SECRET_SALT = "ILB_SECRET_2026_ISHIRA_LAB"

def get_machine_id():
    """Берет уникальный ID компьютера (MAC-адрес или имя)"""
    try:
        # Пытаемся получить MAC-адрес (работает на всех ОС)
        mac = hex(platform.node().__hash__()) + hex(os.cpu_count() or 1)
        return mac
    except:
        return "UNKNOWN_PC"

def generate_key(machine_id):
    """Генерирует ключ для конкретного компьютера (ЭТО ДЕЛАЕШЬ ТОЛЬКО ТЫ)"""
    raw = f"{machine_id}-{SECRET_SALT}".encode()
    key = hashlib.sha256(raw).hexdigest()[:16].upper()  # 16 символов
    # Красиво форматируем: XXXX-XXXX-XXXX-XXXX
    return "-".join([key[i:i+4] for i in range(0, 16, 4)])

def check_key(key):
    """Проверяет, подходит ли ключ к этому компьютеру"""
    my_id = get_machine_id()
    correct_key = generate_key(my_id)
    return key.strip().upper() == correct_key