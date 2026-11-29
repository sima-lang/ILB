import socket

class FiscalPrinter:
    def __init__(self, ip="192.168.1.100", port=9100):
        self.ip = ip
        self.port = port

    def print_receipt(self, order_data):
        """
        order_data: словарь с данными заказа
        Пример: {"total": 500.00, "payment": "terminal", "items": [...]}
        """
        try:
            # Здесь мы формируем команду для кассы.
            # ВНИМАНИЕ: Формат команд зависит от конкретной модели кассы (Атол, Эвотор и т.д.).
            # Чаще всего используется ESC/POS команды или JSON для облачных касс.
            
            # Для примера (упрощенно) отправляем текст на печать:
            text = "ЧЕК\n"
            text += f"Итого: {order_data['total']} руб.\n"
            text += "Спасибо за покупку!\n"
            
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(2)
                s.connect((self.ip, self.port))
                s.sendall(text.encode('cp866', errors='ignore'))
            return True, "Чек отправлен на кассу"
        except Exception as e:
            return False, f"Ошибка: {e}"