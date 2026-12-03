"""Создание и отправка фискальных чеков ФПО (продажа и возврат).

Поток:
  • продажа оформлена -> create_sale(order): создаётся чек «приход», ставится в
    очередь и досылается в фоне (кассира не блокирует);
  • оформлен возврат  -> create_return(order): чек «возврат прихода» со ссылкой на
    чек продажи, тоже в очередь;
  • send_pending()    -> досылает всё, что не ушло (офлайн/ошибки). Зовите по
    расписанию (планировщик Windows) или из админки.

НДС/НсП считаются по ставкам из настроек (FISCAL_VAT_RATE, FISCAL_SALES_TAX_RATE),
по умолчанию 0 — чтобы без осознанной настройки ничего не считалось неверно.
"""
import threading
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db.models import Sum

from ..models import FiscalReceipt, Shift
from ..trusted_time import get_true_now_utc
from .providers import get_provider

MAX_ATTEMPTS = 50


def _rate(name: str, default: str) -> Decimal:
    try:
        return Decimal(str(getattr(settings, name, default)))
    except Exception:
        return Decimal(default)


def _q(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _taxes(total: Decimal):
    """Выделяет НДС и НсП из суммы (налог включён в цену)."""
    total = Decimal(total or 0)
    vat_rate = _rate("FISCAL_VAT_RATE", "0")
    st_rate = _rate("FISCAL_SALES_TAX_RATE", "0")
    vat_amount = _q(total * vat_rate / (Decimal("100") + vat_rate)) if vat_rate else Decimal("0.00")
    st_amount = _q(total * st_rate / (Decimal("100") + st_rate)) if st_rate else Decimal("0.00")
    return vat_rate, vat_amount, st_rate, st_amount


def _items_snapshot(order):
    out = []
    for it in order.items.filter(cancelled=False):
        price = it.price or (it.product.price if it.product else Decimal("0")) or Decimal("0")
        qty = it.quantity or 0
        out.append({
            "name": it.product.name if it.product else "—",
            "qty": qty,
            "price": str(price),
            "total": str(price * qty),
            "options": it.options or [],
        })
    return out


def _send_async(receipt):
    """Отправка в фоне — не задерживает оформление заказа на кассе."""
    threading.Thread(target=send, args=(receipt.id,), daemon=True, name="fiscal-send").start()


def create_sale(order, payment_method=None):
    """Фискальный чек продажи (приход). Идемпотентно: второй раз не создаёт."""
    existing = order.fiscal_receipts.filter(kind="sale").first()
    if existing:
        return existing
    total = Decimal(order.total or 0)
    vat_rate, vat_amount, st_rate, st_amount = _taxes(total)
    r = FiscalReceipt.objects.create(
        order=order, kind="sale",
        payment_method=payment_method or order.payment_method or "cash",
        cashier=order.employee, shift=current_shift(order.employee),
        total=total,
        vat_rate=vat_rate, vat_amount=vat_amount,
        sales_tax_rate=st_rate, sales_tax_amount=st_amount,
        items=_items_snapshot(order),
    )
    _send_async(r)
    return r


def create_return(order, by=None, reason=""):
    """Фискальный чек возврата прихода (ссылается на чек продажи этого заказа)."""
    sale = order.fiscal_receipts.filter(kind="sale").order_by("id").last()
    total = Decimal((sale.total if sale else order.total) or 0)
    vat_rate, vat_amount, st_rate, st_amount = _taxes(total)
    r = FiscalReceipt.objects.create(
        order=order, kind="return", parent=sale,
        payment_method=(sale.payment_method if sale else order.payment_method) or "cash",
        cashier=by or order.employee, shift=current_shift(by or order.employee),
        total=total,
        vat_rate=vat_rate, vat_amount=vat_amount,
        sales_tax_rate=st_rate, sales_tax_amount=st_amount,
        items=(sale.items if sale else _items_snapshot(order)),
        reason=reason or "",
    )
    _send_async(r)
    return r


def send(receipt_id) -> bool:
    """Отправляет один чек через провайдера и обновляет его статус.
    Нет связи -> offline (повторим позже). Ошибка -> failed. Принят -> sent."""
    try:
        receipt = FiscalReceipt.objects.get(id=receipt_id)
    except FiscalReceipt.DoesNotExist:
        return False
    provider = get_provider()
    receipt.attempts = (receipt.attempts or 0) + 1
    try:
        res = provider.send(receipt)
    except Exception as e:  # нет связи / сбой оператора — не теряем чек
        receipt.status = "offline"
        receipt.error = f"{type(e).__name__}: {e}"[:512]
        receipt.save(update_fields=["status", "error", "attempts"])
        return False
    if res.ok:
        receipt.status = "sent"
        receipt.fiscal_sign = res.fiscal_sign or ""
        receipt.operator_doc_id = res.operator_doc_id or ""
        receipt.qr = res.qr or ""
        receipt.sent_at = get_true_now_utc()
        receipt.error = ""
    elif res.offline:
        receipt.status = "offline"
        receipt.error = (res.error or "нет связи")[:512]
    else:
        receipt.status = "failed"
        receipt.error = (res.error or "ошибка оператора")[:512]
    receipt.save()
    return bool(res.ok)


def send_pending(limit: int = 200) -> int:
    """Досылает накопившиеся чеки (pending/offline/failed). Возвращает число принятых."""
    qs = (FiscalReceipt.objects
          .filter(status__in=["pending", "offline", "failed"], attempts__lt=MAX_ATTEMPTS)
          .order_by("id")[:limit])
    sent = 0
    for r in qs:
        if send(r.id):
            sent += 1
    return sent


# ===================== Смена, наличные, X/Z-отчёты =====================

def open_shift(cashier=None):
    """Открывает новую смену, если открытой ещё нет."""
    s = Shift.objects.filter(status="open").order_by("-id").first()
    return s or Shift.objects.create(cashier=cashier, status="open")


def current_shift(cashier=None):
    """Текущая открытая смена; если открытой нет — открывает новую."""
    s = Shift.objects.filter(status="open").order_by("-id").first()
    return s or open_shift(cashier)


def _cash(kind, amount, by=None, note=""):
    amount = Decimal(str(amount))
    if amount <= 0:
        raise ValueError("Сумма должна быть больше нуля")
    r = FiscalReceipt.objects.create(
        kind=kind, shift=current_shift(by), cashier=by,
        payment_method="cash", total=amount, reason=(note or "")[:255],
    )
    _send_async(r)
    return r


def cash_in(amount, by=None, note=""):
    """Внесение наличных в кассу (служебный приход)."""
    return _cash("cash_in", amount, by, note)


def cash_out(amount, by=None, note=""):
    """Изъятие наличных из кассы (инкассация / служебный расход)."""
    return _cash("cash_out", amount, by, note)


def _d(x):
    return str((x or Decimal("0")).quantize(Decimal("0.01")))


def _shift_totals(shift):
    rc = shift.fiscal_receipts

    def ssum(kind, pm=None):
        qs = rc.filter(kind=kind)
        if pm:
            qs = qs.filter(payment_method=pm)
        return qs.aggregate(s=Sum("total"))["s"] or Decimal("0")

    sales = ssum("sale")
    returns = ssum("return")
    sales_cash, sales_card = ssum("sale", "cash"), ssum("sale", "card")
    ret_cash, ret_card = ssum("return", "cash"), ssum("return", "card")
    c_in, c_out = ssum("cash_in"), ssum("cash_out")
    cash_drawer = sales_cash - ret_cash + c_in - c_out
    return {
        "shift": shift.number,
        "cashier": shift.cashier.name if shift.cashier else "",
        "opened_at": shift.opened_at.isoformat() if shift.opened_at else None,
        "closed_at": shift.closed_at.isoformat() if shift.closed_at else None,
        "status": shift.status,
        "sales": _d(sales),
        "returns": _d(returns),
        "net": _d(sales - returns),
        "sales_cash": _d(sales_cash), "sales_card": _d(sales_card),
        "returns_cash": _d(ret_cash), "returns_card": _d(ret_card),
        "cash_in": _d(c_in), "cash_out": _d(c_out),
        "cash_drawer": _d(cash_drawer),
        "sales_count": rc.filter(kind="sale").count(),
        "returns_count": rc.filter(kind="return").count(),
    }


def x_report(shift=None):
    """X-отчёт (без гашения): срез открытой смены. Не фискальный, смену не
    закрывает, можно делать сколько угодно раз."""
    s = shift or Shift.objects.filter(status="open").order_by("-id").first()
    if not s:
        return None
    d = _shift_totals(s)
    d["kind"] = "X"
    d["fiscal"] = False
    return d


def z_report(by=None):
    """Z-отчёт (с гашением): закрывает открытую смену, фиксирует итоги и ставит
    фискальный документ закрытия в очередь отправки в ГНС."""
    s = Shift.objects.filter(status="open").order_by("-id").first()
    if not s:
        return None
    d = _shift_totals(s)
    r = FiscalReceipt.objects.create(
        kind="z_report", shift=s, cashier=by,
        total=Decimal(d["net"]), reason=f"Z-отчёт смены №{s.number}",
    )
    s.status = "closed"
    s.closed_at = get_true_now_utc()
    s.save(update_fields=["status", "closed_at"])
    _send_async(r)
    d["kind"] = "Z"
    d["fiscal"] = True
    d["receipt_id"] = r.id
    return d


def last_z_report():
    """Данные последнего Z-отчёта (для печати копии)."""
    r = FiscalReceipt.objects.filter(kind="z_report").order_by("-id").first()
    if not r or not r.shift:
        return None
    d = _shift_totals(r.shift)
    d["kind"] = "Z"
    d["copy"] = True
    d["receipt_id"] = r.id
    d["fiscal_sign"] = r.fiscal_sign
    return d
