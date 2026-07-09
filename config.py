import os


def get_token():
    """Возвращает токен бота.

    Порядок поиска:
    1. Переменная окружения DISCORD_TOKEN
    2. Файл token.txt рядом с config.py
    3. Ввод от пользователя (и сохранение в token.txt)
    """
    token = os.getenv('DISCORD_TOKEN')
    if token:
        return token.strip()

    token_file = os.path.join(os.path.dirname(__file__), 'token.txt')
    try:
        if os.path.exists(token_file):
            with open(token_file, 'r', encoding='utf-8') as f:
                t = f.read().strip()
                if t:
                    return t
    except Exception:
        pass

    # Запрос у пользователя и сохранение
    try:
        token = input('Введите токен бота: ').strip()
    except Exception:
        token = None

    if token:
        try:
            with open(token_file, 'w', encoding='utf-8') as f:
                f.write(token)
        except Exception:
            pass

    return token
