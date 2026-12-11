"""Точка входа кассы.

Применяет миграции (на новой кассе создаст базу, на существующей догонит схему)
и поднимает сайт на waitress. Статику (CSS/JS) отдаёт WhiteNoise, поэтому ни
отдельный веб-сервер, ни флаг --insecure не нужны.

Запуск при разработке:        python server.py
В собранной кассе:            этот же файл запускает run_kiosk.bat
Адрес кассы:                  http://127.0.0.1:8000/menu/
"""
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

HOST = os.environ.get("BILAL_HOST", "127.0.0.1")
PORT = int(os.environ.get("BILAL_PORT", "8000"))


def main():
    import django
    django.setup()

    from django.core.management import call_command
    call_command("migrate", interactive=False, verbosity=1)
    # Собираем статику (CSS/JS), чтобы WhiteNoise отдавал свежие файлы.
    try:
        call_command("collectstatic", interactive=False, verbosity=0)
    except Exception as e:
        print(f"[static] collectstatic пропущен: {e}")

    from waitress import serve
    from config.wsgi import application
    print(f"Bilal Kassa запущена: http://{HOST}:{PORT}/menu/")
    serve(application, host=HOST, port=PORT, threads=8)


if __name__ == "__main__":
    main()
