"""Middleware: пока касса не настроена — уводим на мастер первого запуска."""
from django.shortcuts import redirect

from .models import is_setup_done

# Пути, доступные без завершённой настройки.
_ALLOW_PREFIXES = ('/setup/', '/static/', '/admin/', '/favicon')


class SetupRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or '/'
        if not any(path.startswith(p) for p in _ALLOW_PREFIXES):
            try:
                done = is_setup_done()
            except Exception:
                # БД ещё не готова (до миграций) — не мешаем запросу.
                done = True
            if not done:
                return redirect('/setup/')
        return self.get_response(request)
