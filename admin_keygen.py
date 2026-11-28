from license import generate_key

print("=== ГЕНЕРАТОР КЛЮЧЕЙ ILB ===")
machine_id = input("Введи код компьютера клиента: ").strip()
if machine_id:
    key = generate_key(machine_id)
    print(f"\nЛицензионный ключ для этого ПК: \n{key}\n")
else:
    print("Ошибка: код пустой")