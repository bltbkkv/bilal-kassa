"""Модуль ФПО (фискальное программное обеспечение) — готов к подключению оператора.

Что здесь есть:
  • providers.py — интерфейс оператора ФПО и заглушка (StubProvider), пока
    реальный оператор не подключён. Заглушка НИЧЕГО не шлёт в ГНС.
  • service.py  — создание фискальных чеков продажи/возврата, снимок позиций,
    расчёт НДС/НсП, очередь отправки с офлайн-режимом и повторами.

Как подключить реального оператора — см. README (раздел «ФПО»).
"""
from .service import (  # noqa: F401
    create_sale, create_return, send, send_pending,
    open_shift, current_shift, cash_in, cash_out,
    x_report, z_report, last_z_report,
)
from .providers import FiscalProvider, SendResult, get_provider  # noqa: F401
