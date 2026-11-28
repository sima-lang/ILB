import hashlib
import os
import platform
from dotenv import load_dotenv

load_dotenv()

# Соль берется из .env или ставится дефолтная
SECRET_SALT = os.getenv("LICENSE_SECRET_SALT", "DEFAULT_SALT_IF_NOT_SET")

def get_machine_id():
    try:
        mac = hex(platform.node().__hash__()) + hex(os.cpu_count() or 1)
        return mac
    except:
        return "UNKNOWN_PC"

def generate_key(machine_id):
    raw = f"{machine_id}-{SECRET_SALT}".encode()
    key = hashlib.sha256(raw).hexdigest()[:16].upper()
    return "-".join([key[i:i+4] for i in range(0, 16, 4)])

def check_key(key):
    my_id = get_machine_id()
    correct_key = generate_key(my_id)
    return key.strip().upper() == correct_key