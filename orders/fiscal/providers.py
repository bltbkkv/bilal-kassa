"""Интерфейс оператора ФПО и заглушка.

РЕАЛЬНОЕ ПОДКЛЮЧЕНИЕ. Когда у вас будет зарегистрированный оператор фискального
ПО и его документация (API), создайте класс-наследник FiscalProvider и
реализуйте send(receipt): отправка чека оператору/в ГНС и возврат результата
(фискальный признак, ID документа, QR). Затем укажите путь к классу в настройке
FISCAL_PROVIDER в config/settings.py, например:

    FISCAL_PROVIDER = "orders.fiscal.myoperator.MyOperatorProvider"

ДО ПОДКЛЮЧЕНИЯ работает StubProvider: он НИЧЕГО не отправляет в налоговую, а лишь
имитирует приём (ставит фиктивные признак/QR), чтобы касса полноценно работала и
копила чеки. Это НЕ делает кассу законной по ФПО — для этого нужен реальный
оператор из реестра ГНС.
"""
from dataclasses import dataclass


@dataclass
class SendResult:
    ok: bool
    fiscal_sign: str = ""      # фискальный признак (ФПД), который вернул оператор
    operator_doc_id: str = ""  # ID документа в системе оператора
    qr: str = ""               # данные/ссылка для QR на чеке
    error: str = ""
    offline: bool = False      # нет связи — положить в офлайн-очередь и повторить позже


class FiscalProvider:
    """Базовый интерфейс оператора ФПО. Реальный оператор переопределяет send()."""

    def send(self, receipt) -> "SendResult":
        raise NotImplementedError


class StubProvider(FiscalProvider):
    """Заглушка на период «готов к подключению»: в ГНС НИЧЕГО не уходит.
    Возвращает детерминированный фиктивный признак, чтобы поток работал."""

    def send(self, receipt) -> "SendResult":
        import hashlib
        base = f"{receipt.id}-{receipt.kind}-{receipt.total}-{receipt.created_at}"
        sign = hashlib.sha1(base.encode("utf-8")).hexdigest()[:16].upper()
        return SendResult(
            ok=True,
            fiscal_sign=sign,
            operator_doc_id=f"STUB-{receipt.id}",
            qr=f"stub://fiscal/{receipt.id}?fp={sign}",
        )


def get_provider() -> FiscalProvider:
    """Возвращает провайдера из настройки FISCAL_PROVIDER (путь к классу).
    Пусто/не задано — заглушка."""
    from django.conf import settings
    path = getattr(settings, "FISCAL_PROVIDER", "") or ""
    if not path:
        return StubProvider()
    import importlib
    module_path, _, cls_name = path.rpartition(".")
    return getattr(importlib.import_module(module_path), cls_name)()
