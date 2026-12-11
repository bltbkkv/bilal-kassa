from django.shortcuts import render
from django.http import  HttpResponseBadRequest
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
import win32ui
from django.views.decorators.http import require_GET
from django.db.models import Q
from collections import defaultdict


from decimal import Decimal, InvalidOperation
import pytz
from django.utils import timezone
from datetime import datetime
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from django.db.models import Q


import json
from decimal import Decimal

from .models import Product, Order, OrderItem, Employee, CategoryOrder
from .trusted_time import get_true_now_utc, get_bishkek_now, clock_drift_warning_message
from django.db.models import Sum, F, ExpressionWrapper, DecimalField
from datetime import datetime
from django.contrib.auth import login

# ===== Защитные помощники (добавлено по итогам аудита) =====
import socket as _socket
import time as _time

_LOCAL_ADDR_CACHE = {'ts': 0.0, 'addrs': {'127.0.0.1', '::1'}}

def _local_addresses():
    """Все адреса самого компьютера (чтобы отличить запрос с этого же
    моноблока от запроса с телефона/другого устройства в сети)."""
    now = _time.time()
    if now - _LOCAL_ADDR_CACHE['ts'] > 60:
        addrs = {'127.0.0.1', '::1'}
        try:
            for info in _socket.getaddrinfo(_socket.gethostname(), None):
                addrs.add(info[4][0])
        except Exception:
            pass
        _LOCAL_ADDR_CACHE['addrs'] = addrs
        _LOCAL_ADDR_CACHE['ts'] = now
    return _LOCAL_ADDR_CACHE['addrs']

def is_local_request(request):
    """True, если запрос пришёл с этого же компьютера (а не из сети)."""
    return request.META.get('REMOTE_ADDR') in _local_addresses()

_PIN_FAILS = {}            # ip -> [число_неудач, время_блокировки_до]
_PIN_MAX_FAILS = 8         # столько ошибок подряд допускается
_PIN_LOCK_SECONDS = 30     # потом вход блокируется на это время

def _pin_blocked(ip):
    rec = _PIN_FAILS.get(ip)
    return bool(rec and rec[1] > _time.time())

def _pin_fail(ip):
    rec = _PIN_FAILS.setdefault(ip, [0, 0.0])
    rec[0] += 1
    if rec[0] >= _PIN_MAX_FAILS:
        rec[0] = 0
        rec[1] = _time.time() + _PIN_LOCK_SECONDS

def _pin_ok(ip):
    _PIN_FAILS.pop(ip, None)


def menu(request):
    emp_id = request.session.get('employee_id')
    employee = Employee.objects.filter(id=emp_id).first() if emp_id else None

    # Берём только активные продукты, сортируем по категории, затем по
    # сохранённому order внутри категории (тот самый drag-and-drop блюд).
    products = Product.objects.filter(is_active=True).order_by('category', 'order', 'id')

    # Список категорий считаем ОТДЕЛЬНЫМ запросом без order_by по order/id —
    # иначе distinct() может упасть на бэкендах вроде PostgreSQL, где DISTINCT
    # требует, чтобы поля из ORDER BY входили в сам SELECT.
    raw_categories = list(
        Product.objects.filter(is_active=True).values_list('category', flat=True).distinct()
    )

    # Сохранённый порядок категорий (drag-and-drop категорий). Категории,
    # для которых ещё нет записи в CategoryOrder (новые/никогда не
    # переставлялись), уходят в конец списка, отсортированные по алфавиту.
    category_positions = dict(CategoryOrder.objects.values_list('name', 'order'))
    categories = sorted(
        raw_categories,
        key=lambda c: (category_positions.get(c, 10**9), c or '')
    )

    return render(request, 'menu.html', {
        'employee': employee,
        'categories': categories,
        'products': products
    })


# ===================== СКИДКИ =====================


def _admin_by_pin(pin, request=None):
    """Проверка PIN администратора. С request — с той же защитой от перебора, что и вход."""
    pin = (pin or '').strip()
    if not pin:
        return None
    ip = request.META.get('REMOTE_ADDR', '?') if request is not None else None
    if ip and _pin_blocked(ip):
        return None
    e = Employee.objects.filter(pin=pin).first()
    if e and (e.role or '').lower() in ('админ', 'admin'):
        if ip:
            _pin_ok(ip)
        return e
    if ip:
        _pin_fail(ip)
    return None


import functools as _functools


def _extract_admin_pin(request):
    """Достаёт PIN администратора из тела (JSON admin_pin), POST или GET."""
    pin = request.POST.get('admin_pin') or request.GET.get('admin_pin')
    if not pin and request.body:
        try:
            pin = (json.loads(request.body.decode('utf-8')) or {}).get('admin_pin')
        except Exception:
            pin = None
    return pin


def admin_pin_required(view):
    """Гейт денежных/фискальных операций: пускает только по PIN администратора
    (с защитой от перебора). Без верного PIN — 403. Заодно защищает от CSRF:
    без знания PIN поддельный запрос ничего не сделает."""
    @_functools.wraps(view)
    def _wrapped(request, *args, **kwargs):
        emp = _admin_by_pin(_extract_admin_pin(request), request)
        if not emp:
            return JsonResponse(
                {"ok": False, "need_admin": True, "error": "Требуется PIN администратора"},
                status=403,
            )
        request.admin_emp = emp
        return view(request, *args, **kwargs)
    return _wrapped


def require_cashier(view):
    """Пускает только залогиненного кассира (есть session['employee_id']).
    Без входа — 403. Для изменяющих операций кассы."""
    @_functools.wraps(view)
    def _wrapped(request, *args, **kwargs):
        emp = Employee.objects.filter(id=request.session.get("employee_id")).first()
        if not emp:
            return JsonResponse(
                {"ok": False, "need_login": True, "error": "Требуется вход кассира"},
                status=403,
            )
        request.cashier = emp
        return view(request, *args, **kwargs)
    return _wrapped


@csrf_exempt
@require_POST
def submit_order(request):
    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return HttpResponseBadRequest('Invalid JSON')

    emp = Employee.objects.filter(id=data.get('employee_id')).first()
    items = data.get('items', [])
    if not items:
        return HttpResponseBadRequest('No items')

    # Защита от двойного оформления: если заказ с этим токеном уже создан
    # (двойной тап / повторная отправка при потере ответа) — возвращаем его же,
    # НЕ создаём второй и НЕ печатаем повторно.
    token = (data.get('client_token') or '').strip() or None
    if token:
        dup = Order.objects.filter(client_token=token).first()
        if dup:
            return JsonResponse({'ok': True, 'receipt_number': dup.receipt_number,
                                 'status': dup.status, 'total': str(dup.total),
                                 'duplicate': True})

    # Проверяем и приводим цену/количество каждой позиции ДО расчёта суммы.
    # Раньше некорректная (пустая/нечисловая) цена — например, у блюда без
    # выставленной цены в админке — роняла сервер необработанным 500 прямо
    # на decimal.InvalidOperation. Теперь — понятная 400-ошибка с указанием,
    # какая именно позиция виновата.
    parsed_items = []
    for i in items:
        try:
            price = Decimal(str(i['price']))
            qty = int(i['qty'])
        except (InvalidOperation, KeyError, TypeError, ValueError):
            return HttpResponseBadRequest(
                f"Некорректная цена или количество у товара id={i.get('id', '?')}"
            )
        if price < 0:
            return HttpResponseBadRequest(
                f"У товара id={i.get('id', '?')} некорректная (отрицательная) цена"
            )
        if qty <= 0:
            return HttpResponseBadRequest(
                f"Некорректное количество у товара id={i.get('id', '?')}"
            )
        parsed_items.append({**i, '_price': price, '_qty': qty})

    # Цена берётся из базы (клиентской цене не доверяем), если она там задана.
    products = {}
    for p in parsed_items:
        product = get_object_or_404(Product, id=int(p['id']))
        products[p['id']] = product
        if product.price is not None:
            p['_price'] = Decimal(product.price)

    total = sum((p['_price'] * p['_qty'] for p in parsed_items), Decimal('0'))

    # создаём заказ через save(), чтобы сработала логика receipt_number
    order = Order(
        employee=emp,
        total=total,
        note=data.get('note', ''),
        status='pending',
        order_type=data.get('order_type', 'here'),
        payment_method=('card' if data.get('payment_method') == 'card' else 'cash'),
        client_token=token,
    )
    from django.db import IntegrityError
    try:
        order.save()
    except IntegrityError:
        # Второй запрос с тем же токеном успел проскочить проверку выше и
        # упёрся в уникальность — вернём уже созданный заказ, без второй печати.
        dup = Order.objects.filter(client_token=token).first()
        if dup:
            return JsonResponse({'ok': True, 'receipt_number': dup.receipt_number,
                                 'status': dup.status, 'total': str(dup.total),
                                 'duplicate': True})
        raise

    for p in parsed_items:
        OrderItem.objects.create(
            order=order,
            product=products[p['id']],
            quantity=p['_qty'],
            price=p['_price'],
            options=p.get('options', [])
        )

    print_receipt_async(order)

    # ФПО: фискальный чек продажи. В фоне, кассира не блокирует; любые сбои
    # фискализации не должны мешать принять заказ.
    try:
        from .fiscal import create_sale
        create_sale(order)
    except Exception as e:
        print(f"[fiscal] чек продажи не создан: {e}")

    # возвращаем только информацию о заказе, без items
    return JsonResponse({
        'ok': True,
        'receipt_number': order.receipt_number,
        'status': order.status,
        'total': str(order.total)
    })

@csrf_exempt
@require_cashier
def mark_order_ready(request, order_id):
    """
    Переводим заказ в статус 'Готово'
    """
    order = get_object_or_404(Order, id=order_id)
    order.status = 'ready'
    order.save()
    return JsonResponse({'ok': True, 'order_id': order.id, 'status': order.status})

def print_receipt_view(request, order_id):
    order = get_object_or_404(Order, id=order_id)


    PRINTER_CASH = "XP-80"   # кассовый принтер
    PRINTER_KITCHEN = "XP-80C (copy 1)"  # кухонный (можно указать другой, если есть)

    def _print_on_printer(printer_name, kitchen_only=False):
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(printer_name)
        pdc.StartDoc(f"Чек №{order.id}")
        pdc.StartPage()

        x, y = 50, 50
        line_height = 80

        def write(line, indent=0):
            nonlocal y
            pdc.TextOut(x + indent, y, line)
            y += line_height

        # Шапка: название бренда (крупно), затем юр.наименование и ИНН
        from .models import get_setting as _gs
        _brand = _gs("brand_name", "Bilal Fried Chicken") or "Bilal Fried Chicken"
        _org = _gs("org_name", "")
        _inn = _gs("org_inn", "")
        write(_brand)
        if _org:
            write(_org)
        if _inn:
            write(f"ИНН: {_inn}")
        write(f"Заказ №{order.id}")
        write(f"Кассир: {order.employee.name if order.employee else '-'}")
        write(f"Дата: {order.order_time.strftime('%d.%m.%Y %H:%M')}")
        write("--------------------------------")

        # Позиции заказа. На кухонном чеке печатаем только те блюда, у которых
        # в админке включён флаг «Печатать на кухонном чеке» (напитки/соусы и т.п.
        # владелец может отключить — больше это не захардкожено по категориям).
        items = order.items.filter(cancelled=False)
        if kitchen_only:
            items = items.filter(product__print_on_kitchen=True)

        for item in items:
            opts = f" ({', '.join(item.options)})" if item.options else ""
            write(f"{item.product.name}{opts} x{item.quantity} — {item.line_total:.2f} сом")

        total = sum(i.line_total for i in items)
        write("--------------------------------")
        write(f"Итого: {total:.2f} сом")

        if order.note:
            write(f"Комментарий: {order.note}")

        write("Спасибо за покупку!")

        pdc.EndPage()
        pdc.EndDoc()
        pdc.DeleteDC()

    # 🔹 Печатаем полный чек на кассовом принтере
    try:
        _print_on_printer(PRINTER_CASH)
    except Exception as e:
        print(f"Ошибка печати на кассовом принтере: {e}")

    # 🔹 Кухонный чек — только блюда с флагом «Печатать на кухонном чеке».
    # Если таких в заказе нет — кухонный чек не печатаем вовсе.
    try:
        if order.items.filter(cancelled=False, product__print_on_kitchen=True).exists():
            _print_on_printer(PRINTER_KITCHEN, kitchen_only=True)
    except Exception as e:
        print(f"Ошибка печати на кухонном принтере: {e}")

    return JsonResponse({'ok': True, 'order_id': order.id, 'status': order.status})


@csrf_exempt
@require_POST
def get_employee_id(request):
    ip = request.META.get('REMOTE_ADDR', '?')
    if _pin_blocked(ip):
        return JsonResponse({'error': 'Слишком много попыток. Подождите полминуты.'}, status=429)

    # PIN принимаем только из тела POST (раньше был в URL — попадал в логи/историю).
    pin = ''
    if request.body:
        try:
            pin = (json.loads(request.body.decode('utf-8')) or {}).get('pin') or ''
        except Exception:
            pin = ''
    pin = (pin or request.POST.get('pin') or '').strip()
    # .filter().first() вместо .get(): если у двух сотрудников случайно одинаковый
    # PIN, раньше был вылет 500, теперь просто входит первый.
    employee = Employee.objects.filter(pin=pin).first() if pin else None
    if employee is None:
        _pin_fail(ip)
        return JsonResponse({'error': 'Неверный PIN'}, status=400)

    _pin_ok(ip)
    request.session['employee_id'] = employee.id  # сохраняем кассира
    return JsonResponse({'id': employee.id})

from datetime import datetime
from decimal import Decimal
from collections import defaultdict

from django.db.models import Sum, F, DecimalField, ExpressionWrapper, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render

from .models import Order, OrderItem, DeletedItem

from datetime import datetime
from decimal import Decimal
from collections import defaultdict

from django.db.models import Sum, F, DecimalField, ExpressionWrapper, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import render
from .models import Order, OrderItem, DeletedItem
import pytz
from django.utils import timezone
from django.db.models import Sum, F, ExpressionWrapper, DecimalField
from decimal import Decimal
from datetime import datetime
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

BISHKEK_TZ = pytz.timezone("Asia/Bishkek")

@csrf_exempt
def report_by_date(request):
    login_required = not request.session.get('report_access_granted')
    now_bishkek = get_bishkek_now()

    def get_cashier_name(emp):
        if not emp:
            return "Неизвестный"
        if getattr(emp, 'name', None) and emp.name.strip():
            return emp.name.strip()
        if getattr(emp, 'user', None) and emp.user and getattr(emp.user, 'username', None):
            return emp.user.username.strip()
        return "Неизвестный"

    def D(val):
        s = (val or '').strip().replace(',', '.')
        try:
            return Decimal(s) if s else Decimal('0')
        except Exception:
            return Decimal('0')

    # --- POST (сформировать отчёт) ---
    if request.method == 'POST':
        if login_required:
            from .models import get_setting
            password = request.POST.get('password')
            # Пароль берётся из настроек (владелец меняет его в админке, раздел
            # «Настройки»). Если не задан — исторический пароль по умолчанию.
            if password and password == get_setting('report_password', '28062006'):
                request.session['report_access_granted'] = True
                login_required = False
            else:
                return render(request, 'report_by_date.html', {
                    'login_required': True,
                    'login_error': 'Неверный пароль'
                })

        start_date = request.POST.get('start')
        end_date = request.POST.get('end')
        start_time = request.POST.get('start_time') or '00:00'
        end_time = request.POST.get('end_time') or '23:59'

        try:
            start_dt = datetime.strptime(f"{start_date} {start_time}", "%Y-%m-%d %H:%M")
            end_dt = datetime.strptime(f"{end_date} {end_time}", "%Y-%m-%d %H:%M")
            start_dt = BISHKEK_TZ.localize(start_dt)
            end_dt = BISHKEK_TZ.localize(end_dt)
        except Exception:
            start_dt = None
            end_dt = None

        orders = Order.objects.filter(cancelled=False)
        if start_dt and end_dt:
            orders = orders.filter(order_time__range=(start_dt, end_dt))

        total = orders.aggregate(Sum('total'))['total__sum'] or Decimal('0')
        count = orders.count()

        profit = OrderItem.objects.filter(order__in=orders, cancelled=False).aggregate(
            total_profit=Sum(
                ExpressionWrapper(
                    (F('price') - F('product__cost_price')) * F('quantity'),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        )['total_profit'] or Decimal('0')

        items_profit = OrderItem.objects.filter(order__in=orders, cancelled=False).values(
            'product__name',
            'product__price',
            'product__cost_price'
        ).annotate(
            total_qty=Sum('quantity'),
            total_profit=Sum(
                ExpressionWrapper(
                    (F('price') - F('product__cost_price')) * F('quantity'),
                    output_field=DecimalField(max_digits=12, decimal_places=2)
                )
            )
        ).order_by('-total_profit')

        # расход ингредиентов
        # расход ингредиентов (общий для POST и GET)
        ingredients_usage_qs = (
            OrderItem.objects
            .filter(order__in=orders, cancelled=False)
            .values('product__ingredient_type')
            .annotate(
                used=Sum(
                    ExpressionWrapper(
                        F('quantity') * Coalesce(F('product__ingredient_usage'), Value(0)),
                        output_field=DecimalField(max_digits=12, decimal_places=2)
                    )
                )
            )
        )
        usage_by_full_name = {
            (row['product__ingredient_type'] or '').strip(): (row['used'] or Decimal('0'))
            for row in ingredients_usage_qs
        }

        # --- подсчёт остатков ингредиентов ---
        delivered_lavash_m = D(request.POST.get('delivered_lavash_m') or request.GET.get('delivered_lavash_m') or '0')
        delivered_lavash_l = D(request.POST.get('delivered_lavash_l') or request.GET.get('delivered_lavash_l') or '0')
        delivered_lavash_s = D(request.POST.get('delivered_lavash_s') or request.GET.get('delivered_lavash_s') or '0')
        delivered_bun = D(request.POST.get('delivered_bun') or request.GET.get('delivered_bun') or '0')
        delivered_strips = D(request.POST.get('delivered_strips') or request.GET.get('delivered_strips') or '0')
        delivered_wings = D(request.POST.get('delivered_wings') or request.GET.get('delivered_wings') or '0')

        ING_MAP = {
            'lavash_m': 'М-лаваш',
            'lavash_l': 'Л-лаваш',
            'lavash_s': 'Сырный лаваш',
            'bun': 'Булочка',
            'strips': 'Стрипсы',
            'wings': 'Крылышки',
        }
        supplies_short = {
            'lavash_m': delivered_lavash_m,
            'lavash_l': delivered_lavash_l,
            'lavash_s': delivered_lavash_s,
            'bun': delivered_bun,
            'strips': delivered_strips,
            'wings': delivered_wings,
        }

        ingredients_rows = []
        for short_key, delivered in supplies_short.items():
            used = usage_by_full_name.get(short_key, Decimal('0'))
            left = delivered - used
            if left < 0:
                left = Decimal('0')
            ingredients_rows.append({
                'name': ING_MAP[short_key],
                'delivered': delivered,
                'used': used,
                'left': left
            })

        # отмены
        cancelled_orders = Order.objects.filter(cancelled=True, cancelled_by__isnull=False)
        cancelled_items = OrderItem.objects.filter(cancelled=True, cancelled_by__isnull=False)
        deleted_items   = DeletedItem.objects.filter(cashier__isnull=False)

        if start_dt and end_dt:
            cancelled_orders = cancelled_orders.filter(cancelled_at__range=(start_dt, end_dt))
            cancelled_items = cancelled_items.filter(cancelled_at__range=(start_dt, end_dt))
            deleted_items   = deleted_items.filter(deleted_at__range=(start_dt, end_dt))

        cancelled_by = defaultdict(lambda: {"orders": [], "items": [], "deleted": []})
        for o in cancelled_orders:
            cashier_name = get_cashier_name(o.cancelled_by)
            cancelled_by[cashier_name]["orders"].append(o)
        for it in cancelled_items:
            cashier_name = get_cashier_name(it.cancelled_by)
            cancelled_by[cashier_name]["items"].append(it)
        for di in deleted_items:
            cashier_name = get_cashier_name(di.cashier)
            cancelled_by[cashier_name]["deleted"].append(di)

        cancellations_blocks = []
        for cashier_name in sorted(cancelled_by.keys()):
            data = cancelled_by[cashier_name]
            lines = []
            for o in data["orders"]:
                lines.append({
                    "kind": "order",
                    "title": f"Заказ №{o.receipt_number or o.id}",
                    "amount": o.total,
                    "time": o.cancelled_at
                })
            for it in data["items"]:
                amount = (it.price or Decimal('0')) * (it.quantity or 0)
                lines.append({
                    "kind": "item",
                    "title": f"{getattr(it.product, 'name', 'Неизвестно')} x{it.quantity}",
                    "amount": amount,
                    "time": it.cancelled_at
                })
            for di in data["deleted"]:
                lines.append({
                    "kind": "deleted",
                    "title": f"{di.product_name} x{di.quantity} (удалено)",
                    "amount": None,
                    "time": di.deleted_at
                })
            lines.sort(key=lambda l: l["time"] or get_true_now_utc(), reverse=True)
            cancellations_blocks.append({"cashier": cashier_name, "lines": lines})

        return render(request, 'report_by_date.html', {
            'orders': orders,
            'total': total,
            'count': count,
            'profit': profit,
            'items_profit': items_profit,
            'ingredients_usage': usage_by_full_name,
            'ingredients_rows': ingredients_rows,
            'delivered_lavash_m': delivered_lavash_m,
            'delivered_lavash_l': delivered_lavash_l,
            'delivered_lavash_s': delivered_lavash_s,
            'delivered_bun': delivered_bun,
            'delivered_strips': delivered_strips,
            'delivered_wings': delivered_wings,
            'start_date': start_date,
            'end_date': end_date,
            'start_time': start_time,
            'end_time': end_time,
            'default_start': now_bishkek.date().isoformat(),
            'default_end': (now_bishkek + timezone.timedelta(days=1)).date().isoformat(),
            'default_start_time': '07:00',
            'default_end_time': '05:00',
            'clock_drift_warning': clock_drift_warning_message(),
            'login_required': login_required,
            'cancellations_blocks': cancellations_blocks,
        })

    # --- GET: собираем отмены по выбранному диапазону ---
    now_bishkek = get_bishkek_now()

    # Без пароля не отдаём вообще никаких данных (раньше список отмен и
    # кассиров уходил на страницу даже до ввода пароля — его скрывали только
    # визуально, но он был в коде страницы).
    if login_required:
        return render(request, 'report_by_date.html', {'login_required': True})

    # Берём параметры из формы (если не выбраны — ставим дефолт: business-day
    # с 07:00 сегодня до 05:00 следующего дня, посчитанный по доверенному времени)
    start_date = request.GET.get("start") or now_bishkek.date().isoformat()
    end_date = request.GET.get("end") or (now_bishkek + timezone.timedelta(days=1)).date().isoformat()
    start_time = request.GET.get("start_time") or "07:00"
    end_time = request.GET.get("end_time") or "05:00"

    try:
        start_dt = datetime.strptime(f"{start_date} {start_time}", "%Y-%m-%d %H:%M")
        end_dt = datetime.strptime(f"{end_date} {end_time}", "%Y-%m-%d %H:%M")
        # 🔹 всегда локализуем в Бишкек
        start_dt = BISHKEK_TZ.localize(start_dt)
        end_dt = BISHKEK_TZ.localize(end_dt)
    except Exception:
        start_dt = now_bishkek.replace(hour=0, minute=0, second=0, microsecond=0)
        end_dt = start_dt + timezone.timedelta(days=1)


        # --- отмены по диапазону ---
    # --- отмены по диапазону ---
    cancelled_orders = Order.objects.filter(
        cancelled=True,
        cancelled_by__isnull=False,
        cancelled_at__range=(start_dt, end_dt)
    )

    # полностью отменённые блюда

    # полностью отменённые блюда
    cancelled_items = OrderItem.objects.filter(
        cancelled=True,
        cancelled_by__isnull=False
    ).filter(
        Q(cancelled_at__range=(start_dt, end_dt)) |
        Q(cancelled_at__isnull=True, order__order_time__range=(start_dt, end_dt))
    )

    # частично отменённые блюда
    partial_cancelled_items = OrderItem.objects.filter(
        original_quantity__gt=F('quantity'),
        cancelled_by__isnull=False
    ).filter(
        Q(cancelled_at__range=(start_dt, end_dt)) |
        Q(cancelled_at__isnull=True, order__order_time__range=(start_dt, end_dt))
    )

    deleted_items = DeletedItem.objects.filter(
        cashier__isnull=False,
        deleted_at__range=(start_dt, end_dt)
    )

    # --- группировка по кассирам ---
    cancelled_by = defaultdict(lambda: {"orders": [], "items": [], "deleted": []})
    for o in cancelled_orders:
        cashier_name = get_cashier_name(o.cancelled_by)
        cancelled_by[cashier_name]["orders"].append(o)
    for it in cancelled_items:
        cashier_name = get_cashier_name(it.cancelled_by)
        cancelled_by[cashier_name]["items"].append(it)
    for di in deleted_items:
        cashier_name = get_cashier_name(di.cashier)
        cancelled_by[cashier_name]["deleted"].append(di)

    # --- формирование блоков для модалки ---
    cancellations_blocks = []
    for cashier_name in sorted(cancelled_by.keys()):
        data = cancelled_by[cashier_name]
        lines = []

        # группировка блюд по заказу
        items_by_order = defaultdict(list)
        for it in data["items"]:
            items_by_order[it.order_id].append(it)

        # отменённые заказы + их блюда
        for o in data["orders"]:
            lines.append({
                "kind": "order",
                "title": f"Заказ №{o.receipt_number or o.id}",
                "amount": o.total,
                "time": o.cancelled_at,
                "order_id": o.id,
                "operator": getattr(o.cancelled_by, 'name', '-') if o.cancelled_by else '-'
            })
            for it in items_by_order.get(o.id, []):
                amount = (it.price or Decimal('0')) * (it.quantity or 0)
                lines.append({
                    "kind": "item",
                    "title": f"{getattr(it.product, 'name', 'Неизвестно')} x{it.quantity}",
                    "amount": amount,
                    "time": it.cancelled_at,
                    "order_id": o.id,
                    "operator": getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-'
                })

        # блюда без отменённого заказа
        orphan_items = [it for it in data["items"] if it.order_id not in [o.id for o in data["orders"]]]
        for it in orphan_items:
            amount = (it.price or Decimal('0')) * (it.quantity or 0)
            lines.append({
                "kind": "item",
                "title": f"{getattr(it.product, 'name', 'Неизвестно')} x{it.quantity}",
                "amount": amount,
                "time": it.cancelled_at,
                "order_id": it.order_id,
                "operator": getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-'

            })

        # удалённые позиции
        for di in data["deleted"]:
            lines.append({
                "kind": "deleted",
                "title": f"{di.product_name} x{di.quantity} (удалено)",
                "amount": None,
                "time": di.deleted_at
            })

        # сортировка по времени
        # сортировка по времени
        lines.sort(key=lambda l: l["time"] or get_bishkek_now(), reverse=True)
        cancellations_blocks.append({"cashier": cashier_name, "lines": lines})


    # --- топ отменённых блюд ---
    # --- топ отменённых блюд ---
    cancelled_top_raw = defaultdict(lambda: {"qty": 0, "total": Decimal("0")})

    # полностью отменённые
    for it in cancelled_items:
        name = getattr(it.product, "name", "Неизвестно")
        qty = it.quantity or 0
        price = it.price or Decimal("0")
        cancelled_top_raw[name]["qty"] += qty
        cancelled_top_raw[name]["total"] += price * qty

    # частично отменённые
    for it in partial_cancelled_items:
        name = getattr(it.product, "name", "Неизвестно")
        cancelled_qty = (it.original_quantity or 0) - (it.quantity or 0)
        if cancelled_qty > 0:
            price = it.price or Decimal("0")
            cancelled_top_raw[name]["qty"] += cancelled_qty
            cancelled_top_raw[name]["total"] += price * cancelled_qty

    cancelled_top = [
        {"name": name, "qty": data["qty"], "total": data["total"]}
        for name, data in cancelled_top_raw.items()
    ]
    cancelled_top.sort(key=lambda r: r["total"], reverse=True)

    cancelled_items_log = []

    # полностью отменённые
    for it in cancelled_items:
        amount = (it.price or Decimal('0')) * (it.quantity or 0)
        cancelled_items_log.append({
            "order_id": it.order_id,
            "product": getattr(it.product, 'name', 'Неизвестно'),
            "quantity": it.quantity,
            "amount": amount,
            "time": it.cancelled_at,
            "operator": getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-',
            "status": "cancelled"
        })

    # частично отменённые
    for it in partial_cancelled_items:
        cancelled_qty = (it.original_quantity or 0) - (it.quantity or 0)
        amount = (it.price or Decimal('0')) * cancelled_qty
        cancelled_items_log.append({
            "order_id": it.order_id,
            "product": getattr(it.product, 'name', 'Неизвестно'),
            "quantity": cancelled_qty,
            "amount": amount,
            "time": it.cancelled_at,
            "operator": getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-',
            "status": "partial"
        })

    return render(request, 'report_by_date.html', {
        'login_required': login_required,
        'cancellations_blocks': cancellations_blocks,
        'cancelled_top': cancelled_top,
        'start_date': start_date,
        'end_date': end_date,
        'start_time': start_time,
        'end_time': end_time,
        'default_start': now_bishkek.date().isoformat(),
        'default_end': (now_bishkek + timezone.timedelta(days=1)).date().isoformat(),
        'default_start_time': '07:00',
        'default_end_time': '05:00',
        'clock_drift_warning': clock_drift_warning_message(),
        'cancelled_items_log': cancelled_items_log,
    })


def orders_list(request):
    """
    Список заказов для кассы: готовятся и вызваны.
    """
    orders = Order.objects.filter(
        status__in=['pending', 'called'],  # показываем оба статуса
        cancelled=False
    ).prefetch_related('items').order_by('order_time')
    return render(request, 'orders.html', {'orders': orders})


def logout(request):
    # очищаем только кассира
    if "employee_id" in request.session:
        del request.session["employee_id"]
    return redirect("menu")
from datetime import datetime
from django.shortcuts import redirect
from django.http import JsonResponse
from django.db.models import Sum, F
from django.utils import timezone


def report_receipt(request):
    from django.db.models import Sum, F, IntegerField
    from django.db.models.functions import Coalesce
    from django.utils import timezone
    from django.http import JsonResponse
    from django.shortcuts import redirect
    from datetime import datetime

    PRINTER_NAME = "XP-80"

    start_date = request.GET.get('start')
    end_date = request.GET.get('end')
    start_time = request.GET.get('start_time') or '00:00'
    end_time = request.GET.get('end_time') or '23:59'

    try:
        start_dt_naive = datetime.strptime(f"{start_date} {start_time}", "%Y-%m-%d %H:%M")
        end_dt_naive   = datetime.strptime(f"{end_date} {end_time}", "%Y-%m-%d %H:%M")
        start_dt = timezone.make_aware(start_dt_naive)
        end_dt   = timezone.make_aware(end_dt_naive)
    except Exception:
        start_dt = end_dt = None

    orders = Order.objects.all()

    # Активные заказы
    active_orders = orders.filter(cancelled=False)
    if start_dt and end_dt:
        active_orders = active_orders.filter(order_time__range=(start_dt, end_dt))

    total = active_orders.aggregate(Sum('total'))['total__sum'] or 0
    count = active_orders.count()

    # 📊 Продажи по товарам
    items_sales = (
        OrderItem.objects.filter(order__in=active_orders, cancelled=False)
        .values("product__name", "product__price")
        .annotate(
            total_qty=Coalesce(Sum("quantity"), 0),
            total_sales=Coalesce(
                Sum(F("price") * F("quantity"), output_field=IntegerField()),
                0
            ),
        )
        .order_by("-total_sales")
    )

    # Итоговые суммы
    grand_sales = sum([i["total_sales"] or 0 for i in items_sales])

    try:
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(PRINTER_NAME)
        pdc.StartDoc("Отчёт по товарам")
        pdc.StartPage()

        font = win32ui.CreateFont({
            "name": "Consolas",
            "height": 28,
            "weight": 700
        })
        pdc.SelectObject(font)

        # координаты колонок
        x_name   = 10
        x_price  = 250
        x_qty    = 380
        x_sales  = 480

        y = 20
        line_height = 28
        max_page_height = 1000  # предел по высоте страницы

        def new_page():
            nonlocal y
            pdc.EndPage()
            pdc.StartPage()
            y = 20

        # Вспомогательная функция для переноса длинных названий
        def draw_wrapped_text(pdc, x, y, text, max_width, line_height, font):
            pdc.SelectObject(font)
            words = str(text).split(" ")
            lines = []
            current = ""
            for word in words:
                trial = current + (" " if current else "") + word
                w, _ = pdc.GetTextExtent(trial)
                if w <= max_width:
                    current = trial
                else:
                    if current:
                        lines.append(current)
                    current = word
            if current:
                lines.append(current)

            for line in lines:
                if y > max_page_height:
                    new_page()
                pdc.TextOut(x, y, line)
                y += line_height
            return y, len(lines)

        # Заголовок
        pdc.TextOut(x_name, y, "Mediar Fried Chicken POS"); y += line_height
        pdc.TextOut(x_name, y, "Отчёт по товарам"); y += line_height
        pdc.TextOut(x_name, y, f"{start_date or '-'} {start_time} — {end_date or '-'} {end_time}"); y += line_height
        pdc.TextOut(x_name, y, f"Количество заказов: {count}"); y += line_height

        pdc.TextOut(x_name, y, f"Общая сумма продаж: {grand_sales:.0f} сом"); y += line_height
        y += line_height

        # Шапка таблицы
        pdc.TextOut(x_name,   y, "Товар")
        pdc.TextOut(x_price,  y, "Цена")
        pdc.TextOut(x_qty,    y, "Кол-во")
        pdc.TextOut(x_sales,  y, "Продажи")
        y += line_height

        # Данные по товарам
        for item in items_sales:
            if y > max_page_height:
                new_page()

            y_before = y
            y, lines_count = draw_wrapped_text(
                pdc, x_name, y, item["product__name"],
                x_price - x_name - 10, line_height, font
            )

            pdc.TextOut(x_price, y_before, f"{item['product__price'] or 0:.0f}")
            pdc.TextOut(x_qty,   y_before, str(item["total_qty"]))
            pdc.TextOut(x_sales, y_before, f"{item['total_sales'] or 0:.0f}")

            y += line_height

        pdc.EndPage()
        pdc.EndDoc()
        pdc.DeleteDC()
    except Exception as e:
        return JsonResponse({'error': f'Ошибка печати отчёта: {e}'}, status=500)

    return redirect("report_by_date")


def reports(request):
    start = get_bishkek_now().replace(hour=0, minute=0, second=0, microsecond=0)
    summary = Order.objects.filter(order_time__gte=start).aggregate(total=Sum('total'))
    top_products = (OrderItem.objects
                    .values('product__name')
                    .annotate(sum_qty=Sum('quantity'))
                    .order_by('-sum_qty')[:5])
    return render(request, 'reports.html', {
        'day_total': summary['total'] or Decimal('0.00'),
        'top_products': top_products,
    })


from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import Order, OrderItem, Employee


@require_cashier
def cancel_order(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    order.cancelled = True

    # берём кассира из сессии
    emp_id = request.session.get("employee_id")
    emp = Employee.objects.filter(id=emp_id).first()
    order.cancelled_by = emp
    order.cancelled_at = get_true_now_utc()  # ✅ фикс: время отмены (доверенное)

    order.save()
    return JsonResponse({'ok': True, 'order_cancelled': True})


@csrf_exempt
@admin_pin_required
def return_order(request, order_id):
    """Возврат заказа через ФПО. Если по заказу был фискальный чек продажи —
    оформляется фискальный чек возврата прихода (уходит в очередь ГНС). Если
    продажа ещё не фискализирована (черновик) — просто аннулируем, фискальный
    чек не нужен. Заменяет прежнюю «отмену»."""
    order = get_object_or_404(Order, id=order_id)
    emp = Employee.objects.filter(id=request.session.get("employee_id")).first()

    reason = ""
    if request.body:
        try:
            reason = (json.loads(request.body.decode("utf-8")) or {}).get("reason", "") or ""
        except Exception:
            reason = ""

    receipt = None
    had_sale = order.fiscal_receipts.filter(kind="sale").exists()
    if had_sale and not order.returned:
        try:
            from .fiscal import create_return
            receipt = create_return(order, by=emp, reason=reason)
        except Exception as e:
            print(f"[fiscal] чек возврата не создан: {e}")

    now = get_true_now_utc()
    order.returned = True
    order.returned_by = emp
    order.returned_at = now
    # Для совместимости со старой отчётностью и возврата напитков на склад
    # (сигнал handle_order_cancellation) помечаем заказ как отменённый.
    order.cancelled = True
    order.cancelled_by = emp
    order.cancelled_at = now
    order.save()

    return JsonResponse({
        "ok": True,
        "returned": True,
        "fiscal": bool(receipt),
        "fiscal_status": receipt.status if receipt else ("no_sale" if not had_sale else "exists"),
    })


from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from .models import Order, OrderItem, Employee

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from .models import OrderItem, Employee

@require_cashier
def cancel_order_item(request, item_id):
    item = get_object_or_404(OrderItem, id=item_id)
    item.cancelled = True

    # берём кассира из сессии
    emp_id = request.session.get("employee_id")
    emp = Employee.objects.filter(id=emp_id).first()

    item.cancelled_by = emp
    item.cancelled_at = get_true_now_utc()   # ✅ фикс: время отмены блюда (доверенное)
    item.save()

    return JsonResponse({"ok": True, "item_cancelled": True})


@require_cashier
def toggle_paid(request, order_id):
    try:
        order = Order.objects.get(id=order_id)
        order.is_paid = not order.is_paid
        order.save()
        return JsonResponse({"ok": True, "is_paid": order.is_paid})
    except Order.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Заказ не найден"})


# views.py


from django.shortcuts import render, get_object_or_404
from django.db.models import Q
from django.views.decorators.http import require_GET
from .models import Order, Product, Employee  # убедитесь, что Employee импортирован

from django.shortcuts import render, get_object_or_404
from django.db.models import Q
from django.views.decorators.http import require_GET
from .models import Order, Product, Employee


# ===== API: добавление позиции =====


# views.py
import json
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404
from .models import Order, OrderItem


import pytz

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET
import pytz
@csrf_exempt
@require_GET
def order_receipt_reprint(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    print("RAW:", order.order_time, order.order_time.tzinfo, repr(order.order_time))

    items = order.items.filter(cancelled=False)
    operator = getattr(order, "employee", None)
    operator_name = getattr(operator, "name", "-") if operator else "-"

    # ===== FIX: перевод времени в Бишкек (UTC -> Asia/Bishkek) =====
    tz = pytz.timezone("Asia/Bishkek")
    order_dt = order.order_time
    if getattr(order_dt, "tzinfo", None) is None:
        # наивную дату трактуем как UTC и переводим в Бишкек
        order_dt_local = pytz.utc.localize(order_dt).astimezone(tz)
    else:
        # aware-дата (например, UTC) -> перевод напрямую в Бишкек
        order_dt_local = order_dt.astimezone(tz)

    # 🔹 Функция для переноса длинных названий (как в print_receipt_direct)
    def draw_row(pdc, y, name, qty, price, total,
                 x_name, x_qty, x_price, x_total, line_h, font_bold):
        pdc.SelectObject(font_bold)
        max_width = x_qty - x_name - 10
        text = str(name)

        # Разбиваем на токены (по пробелам, дефисам, скобкам)
        tokens, buf = [], []
        for ch in text:
            if ch.isspace() or ch in "-()":
                if buf:
                    tokens.append("".join(buf)); buf = []
                tokens.append(ch)
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))

        lines, current, i = [], "", 0
        while i < len(tokens):
            tok = tokens[i]
            trial = current + tok
            w, _ = pdc.GetTextExtent(trial)
            if w <= max_width:
                current = trial
                i += 1
            else:
                if not current.strip():
                    # режем слишком длинное слово посимвольно
                    cut = 1
                    while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                        cut += 1
                    part = tok[:cut-1] if cut > 1 else tok[:1]
                    lines.append(part)
                    rest = tok[len(part):]
                    if rest:
                        tokens[i] = rest
                    else:
                        i += 1
                else:
                    lines.append(current.strip())
                    current = ""
        if current.strip():
            lines.append(current.strip())

        # 🔹 Название (в несколько строк)
        for idx, line in enumerate(lines):
            pdc.TextOut(x_name, y, line)
            if idx == 0:
                # только на первой строке выводим цифры
                pdc.TextOut(x_qty,   y, f"{int(qty)}")
                pdc.TextOut(x_price, y, f"{int(price)}")
                pdc.TextOut(x_total, y, f"{int(total)}")
            y += line_h

        return y

    # Перепечать — это предчек, печатается ТОЛЬКО на кассовом принтере,
    # кухню трогать не нужно (так задумано).
    print_to_printer(
        "XP-80",
        order.receipt_number,
        order_dt_local,
        items,
        kitchen=False,
        order_type="",
        operator_name=operator_name,  # передаём функцию в печать
    )

    return JsonResponse({"ok": True})


from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.shortcuts import get_object_or_404
from .models import Order
  # импортируем функцию


# ---------------------------------------------------------------------------
# Печать чеков в фоне.
# Раньше print_receipt_direct() вызывался ПРЯМО внутри запроса (создание
# заказа, повторная печать). Пока принтер печатал/был занят/выключен —
# касса стояла и не реагировала на нажатия. Теперь чек ставится в очередь,
# а единственный фоновый поток печатает его отдельно. Ответ кассе уходит
# мгновенно, даже если принтер выключен или завис.
# ---------------------------------------------------------------------------
import threading as _threading
import queue as _queue
from django.db import connection as _db_connection

_print_queue = _queue.Queue()


def _print_worker():
    while True:
        order_id = _print_queue.get()
        try:
            order = Order.objects.get(id=order_id)
            print_receipt_direct(order)
        except Exception as e:
            print(f"[print] Не удалось напечатать чек заказа {order_id}: {e}")
        finally:
            # у фонового потока своё соединение с БД — закрываем, чтобы не копить
            try:
                _db_connection.close()
            except Exception:
                pass
            _print_queue.task_done()


_threading.Thread(target=_print_worker, daemon=True, name="receipt-printer").start()


def print_receipt_async(order):
    """Ставит печать чека в очередь и сразу возвращает управление.
    Касса не зависнет, даже если принтер выключен, занят или сломан."""
    try:
        _print_queue.put_nowait(getattr(order, "id", order))
    except Exception as e:
        print(f"[print] Не удалось поставить чек в очередь: {e}")


def print_receipt_direct(order):
    import win32ui
    import win32print
    from decimal import Decimal
    import pytz

    # Часовой пояс всегда Бишкек
    tz = pytz.timezone("Asia/Bishkek")
    order_dt = order.order_time
    if getattr(order_dt, "tzinfo", None) is None:
        order_dt = tz.localize(order_dt)
    else:
        order_dt = order_dt.astimezone(tz)

    # Номер заказа
    order_no = getattr(order, "receipt_number", None) or getattr(order, "number", None) or 0

    # Имена принтеров
    PRINTER_CLIENT = "XP-80"
    PRINTER_KITCHEN = "XP-80C (copy 1)"
    PRINTER_KITCHEN_2 = "XP-80D"

    # Тип заказа (определим из позиций)
    order_type = ""

    # Шрифты
    font_bold = win32ui.CreateFont({"name": "Consolas", "height": 28, "weight": 800})
    font_order_no = win32ui.CreateFont({"name": "Consolas", "height": 60, "weight": 800})
    font_order_type = win32ui.CreateFont({"name": "Consolas", "height": 48, "weight": 800})
    font_grand_total = win32ui.CreateFont({"name": "Consolas", "height": 72, "weight": 800})

    # Разметка
    margin_left = 10
    line_h = 28
    x_name = margin_left
    x_qty = margin_left + 250
    x_price = margin_left + 340
    x_total = margin_left + 440
    RIGHT_EDGE = margin_left + 560
    FULL_LINE = "=" * 60

    # Утилиты (кассовый чек)
    def draw_text(pdc, x, y, text, font=font_bold):
        pdc.SelectObject(font)
        pdc.TextOut(x, y, str(text))

    def draw_right(pdc, y, text, x_right, font=font_bold):
        pdc.SelectObject(font)
        w, _ = pdc.GetTextExtent(str(text))
        pdc.TextOut(x_right - w, y, str(text))

    def draw_center(pdc, y, text, size=36):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": 800})
        pdc.SelectObject(font_line)
        w, _ = pdc.GetTextExtent(str(text))
        x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
        pdc.TextOut(x_center, y, str(text))

    # Перенос строк для длинных наименований (кассовый чек)
    def draw_row(pdc, y, name, qty, price, total):
        pdc.SelectObject(font_bold)
        max_width = x_qty - x_name - 10
        text = str(name)

        tokens, buf = [], []
        for ch in text:
            if ch.isspace() or ch in "-()":
                if buf:
                    tokens.append("".join(buf)); buf = []
                tokens.append(ch)
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))

        lines, current, i = [], "", 0
        while i < len(tokens):
            tok = tokens[i]
            trial = current + tok
            w, _ = pdc.GetTextExtent(trial)
            if w <= max_width:
                current = trial
                i += 1
            else:
                if not current.strip():
                    cut = 1
                    while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                        cut += 1
                    part = tok[:cut-1] if cut > 1 else tok[:1]
                    lines.append(part)
                    rest = tok[len(part):]
                    if rest:
                        tokens[i] = rest
                    else:
                        i += 1
                else:
                    lines.append(current.strip())
                    current = ""
        if current.strip():
            lines.append(current.strip())

        for idx, line in enumerate(lines):
            draw_text(pdc, x_name, y, line)
            if idx == 0:
                draw_text(pdc, x_qty, y, f"{int(qty)}")
                draw_text(pdc, x_price, y, f"{int(price)}")
                draw_text(pdc, x_total, y, f"{int(total)}")
            y += line_h

        return y

    # ===== Клиентский чек =====
    try:
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(PRINTER_CLIENT)
        pdc.StartDoc(f"Клиентский чек №{order_no}")
        y = 0
        pdc.StartPage()

        # Шапка
        draw_center(pdc, y, f"ЗАКАЗ №{order_no}", size=60); y += 70
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        from .models import get_setting as _gs
        draw_center(pdc, y, (_gs("brand_name", "Bilal Fried Chicken") or "Bilal Fried Chicken").upper(), size=36); y += 40
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h

        # Оператор и время
        operator = getattr(order, "employee", None)
        operator_name = getattr(operator, "name", "-") if operator else "-"
        draw_text(pdc, x_name, y, f"Оператор: {operator_name}"); y += line_h
        draw_text(pdc, x_name, y, order_dt.strftime('%Y.%m.%d %H:%M:%S')); y += line_h

        # Определение типа заказа по категориям/названиям
        for item in order.items.filter(cancelled=False):
            product = getattr(item, "product", None)
            if not product:
                continue
            category = getattr(product, "category", None)
            if isinstance(category, str):
                cat_name = (category or "").strip().lower()
            else:
                cat_name = (getattr(category, "name", "") or "").strip().lower()
            prod_name = (getattr(product, "name", "") or "").strip().lower()

            if "доставка" in cat_name or "доставка" in prod_name:
                order_type = "Доставка"; break
            elif "с собой" in cat_name or "с собой" in prod_name:
                order_type = "С собой"
            elif "здесь" in cat_name or "здесь" in prod_name:
                order_type = "Здесь"; break

        # Таблица
        draw_text(pdc, x_name, y, "Наименование")
        draw_text(pdc, x_qty, y, "К-во")
        draw_text(pdc, x_price, y, "Цена")
        draw_text(pdc, x_total, y, "Сумма"); y += line_h
        draw_text(pdc, x_name, y, "-" * 50); y += line_h

        # Строки и итог
        total_sum = Decimal("0")
        for item in order.items.filter(cancelled=False):
            qty = Decimal(item.quantity)
            price = Decimal(item.price or item.product.price)
            line_total = price * qty
            total_sum += line_total
            y = draw_row(pdc, y, item.product.name, qty, price, line_total)

        # Итог
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        draw_text(pdc, x_name, y, "ИТОГО:", font=font_grand_total)
        draw_right(pdc, y, f"{int(total_sum)} сом", RIGHT_EDGE, font=font_grand_total); y += 80
        draw_center(pdc, y, f"{order_type}", size=48); y += 60
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        draw_center(pdc, y, "Оплата: Наличные", size=28); y += line_h
        draw_center(pdc, y, "Спасибо за покупку!", size=36); y += 40
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h

        pdc.EndPage()
        pdc.EndDoc()
        pdc.DeleteDC()
    except Exception as e:
        print(f"Ошибка печати клиентского чека: {e}")

    # ===== Функция Beep =====
    def send_beep(printer_name):
        try:
            hPrinter = win32print.OpenPrinter(printer_name)
            hJob = win32print.StartDocPrinter(hPrinter, 1, ("Beep", None, "RAW"))
            win32print.StartPagePrinter(hPrinter)
            # ESC B n t → 3 сигнала по 500 мс
            win32print.WritePrinter(hPrinter, b'\x1b\x42\x03\x05')
            win32print.EndPagePrinter(hPrinter)
            win32print.EndDocPrinter(hPrinter)
            win32print.ClosePrinter(hPrinter)
        except Exception as e:
            print(f"Ошибка отправки Beep: {e}")

    # ===== Кухонный чек (исключаем ряд категорий) =====
    try:
        # Собираем позиции с их категориями
        kitchen_items = []
        for item in order.items.filter(cancelled=False):
            product = getattr(item, "product", None)
            if not product:
                continue

            # Название категории
            category = getattr(product, "category", None)
            if isinstance(category, str):
                cat_name = (category or "").strip().lower()
            else:
                cat_name = (getattr(category, "name", "") or "").strip().lower()

            kitchen_items.append((getattr(product, "name", ""), int(item.quantity), cat_name))

        # Если нет позиций — не печатаем
        if not kitchen_items:
            return

        # Категории, которые исключаем из кухонного чека
        excluded_categories = {
            "чай кофе",
            "горячие самсы",
            "десерты",
            "горячие напитки",
            "напитки",
            "соус",
            "макаронсы",
        }

        # Если все позиции из исключаемых — не печатаем
        if all(cat in excluded_categories for _, _, cat in kitchen_items):
            return

        # Печатаем только позиции, которые НЕ входят в исключаемые категории
        printable_items = [
            (name, qty) for name, qty, cat in kitchen_items
            if cat not in excluded_categories
        ]
        if not printable_items:
            return

        # Печать кухонного чека
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(PRINTER_KITCHEN)
        pdc.StartDoc(f"Кухонный чек №{order_no}")

        # Звуковой сигнал до печати
        send_beep(PRINTER_KITCHEN)

        y = 0
        pdc.StartPage()

        # Утилита центрирования (кухонный чек)
        def draw_center_kitchen(pdc, y, text, size=36):
            font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": 800})
            pdc.SelectObject(font_line)
            s = str(text)
            w, _ = pdc.GetTextExtent(s)
            x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
            pdc.TextOut(x_center, y, s)

        # Центрированный перенос длинных строк (кухонный чек)
        def draw_center_wrap(pdc, y, text, size=43, max_width=RIGHT_EDGE - margin_left):
            font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": 800})
            pdc.SelectObject(font_line)
            s = str(text)

            # Токенизация по словам и разделителям
            tokens, buf = [], []
            for ch in s:
                if ch.isspace() or ch in "-()":
                    if buf:
                        tokens.append("".join(buf)); buf = []
                    tokens.append(ch)
                else:
                    buf.append(ch)
            if buf:
                tokens.append("".join(buf))

            lines, current, i = [], "", 0
            while i < len(tokens):
                tok = tokens[i]
                trial = current + tok
                w, _ = pdc.GetTextExtent(trial)
                if w <= max_width:
                    current = trial
                    i += 1
                else:
                    if not current.strip():
                        cut = 1
                        while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                            cut += 1
                        part = tok[:cut-1] if cut > 1 else tok[:1]
                        lines.append(part)
                        rest = tok[len(part):]
                        if rest:
                            tokens[i] = rest
                        else:
                            i += 1
                    else:
                        lines.append(current.strip())
                        current = ""
            if current.strip():
                lines.append(current.strip())

            for line in lines:
                w, _ = pdc.GetTextExtent(line)
                x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
                pdc.TextOut(x_center, y, line)
                y += size  # шаг вниз равен высоте шрифта

            return y

        # Заголовок
        draw_center_kitchen(pdc, y, "КУХНЯ", size=48); y += 60
        draw_center_kitchen(pdc, y, f"{order_type}", size=54); y += 65
        draw_center_kitchen(pdc, y, f"ЗАКАЗ №{order_no}", size=64); y += 60
        draw_center_kitchen(pdc, y, order_dt.strftime('%d.%m.%Y %H:%M'), size=36); y += 45
        draw_center_kitchen(pdc, y, FULL_LINE, size=32); y += 40

        # Печать блюд (только те, которые не из исключаемых категорий) — с переносом
        for name, qty in printable_items:
            y = draw_center_wrap(pdc, y, f"{name} × {qty}", size=43)
            y += 10  # небольшой дополнительный отступ между блюдами

        pdc.EndPage()
        pdc.EndDoc()
        pdc.DeleteDC()
    except Exception as e:
        print(f"Ошибка печати кухонного чека: {e}")

  # ===== Кухонный чек (исключаем ряд категорий) =====
    try:
        # Собираем позиции с их категориями
        kitchen_items = []
        for item in order.items.filter(cancelled=False):
            product = getattr(item, "product", None)
            if not product:
                continue

            # Название категории
            category = getattr(product, "category", None)
            if isinstance(category, str):
                cat_name = (category or "").strip().lower()
            else:
                cat_name = (getattr(category, "name", "") or "").strip().lower()

            kitchen_items.append((getattr(product, "name", ""), int(item.quantity), cat_name))

        # Если нет позиций — не печатаем
        if not kitchen_items:
            return

        # Категории, которые исключаем из кухонного чека
        excluded_categories = {
            "чай кофе",
            "горячие самсы",
            "десерты",
            "горячие напитки",
            "напитки",
            "соус",
            "макаронсы",
        }

        # Если все позиции из исключаемых — не печатаем
        if all(cat in excluded_categories for _, _, cat in kitchen_items):
            return

        # Печатаем только позиции, которые НЕ входят в исключаемые категории
        printable_items = [
            (name, qty) for name, qty, cat in kitchen_items
            if cat not in excluded_categories
        ]
        if not printable_items:
            return

        # Принтер XP-80D не используется — второй кухонный чек не печатаем.
        return

        # (код печати на XP-80D отключён)
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(PRINTER_KITCHEN_2)
        pdc.StartDoc(f"Кухонный чек №{order_no}")


        y = 0
        pdc.StartPage()

        # Утилита центрирования (кухонный чек)
        def draw_center_kitchen(pdc, y, text, size=36):
            font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": 800})
            pdc.SelectObject(font_line)
            s = str(text)
            w, _ = pdc.GetTextExtent(s)
            x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
            pdc.TextOut(x_center, y, s)

        # Центрированный перенос длинных строк (кухонный чек)
        def draw_center_wrap(pdc, y, text, size=43, max_width=RIGHT_EDGE - margin_left):
            font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": 800})
            pdc.SelectObject(font_line)
            s = str(text)

            # Токенизация по словам и разделителям
            tokens, buf = [], []
            for ch in s:
                if ch.isspace() or ch in "-()":
                    if buf:
                        tokens.append("".join(buf)); buf = []
                    tokens.append(ch)
                else:
                    buf.append(ch)
            if buf:
                tokens.append("".join(buf))

            lines, current, i = [], "", 0
            while i < len(tokens):
                tok = tokens[i]
                trial = current + tok
                w, _ = pdc.GetTextExtent(trial)
                if w <= max_width:
                    current = trial
                    i += 1
                else:
                    if not current.strip():
                        cut = 1
                        while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                            cut += 1
                        part = tok[:cut-1] if cut > 1 else tok[:1]
                        lines.append(part)
                        rest = tok[len(part):]
                        if rest:
                            tokens[i] = rest
                        else:
                            i += 1
                    else:
                        lines.append(current.strip())
                        current = ""
            if current.strip():
                lines.append(current.strip())

            for line in lines:
                w, _ = pdc.GetTextExtent(line)
                x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
                pdc.TextOut(x_center, y, line)
                y += size  # шаг вниз равен высоте шрифта

            return y

        # Заголовок
        draw_center_kitchen(pdc, y, "КУХНЯ", size=48); y += 60
        draw_center_kitchen(pdc, y, f"{order_type}", size=54); y += 65
        draw_center_kitchen(pdc, y, f"ЗАКАЗ №{order_no}", size=64); y += 60
        draw_center_kitchen(pdc, y, order_dt.strftime('%d.%m.%Y %H:%M'), size=36); y += 45
        draw_center_kitchen(pdc, y, FULL_LINE, size=32); y += 40

        # Печать блюд (только те, которые не из исключаемых категорий) — с переносом
        for name, qty in printable_items:
            y = draw_center_wrap(pdc, y, f"{name} × {qty}", size=43)
            y += 10  # небольшой дополнительный отступ между блюдами

        pdc.EndPage()
        pdc.EndDoc()
        pdc.DeleteDC()
    except Exception as e:
        print(f"Ошибка печати кухонного чека: {e}")


def print_receipt_view(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    print_receipt_async(order)   # печать чека (в фоне, касса не ждёт принтер)
    order.status = 'pending'      # 🔹 оставляем заказ в списке "Заказы"
    order.save()
    return JsonResponse({'ok': True, 'order_id': order.id, 'status': order.status})


from django.views.decorators.http import require_GET
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from .models import Order
import traceback
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET
import pytz
from datetime import datetime

@require_GET
def reprint_receipt_view(request, order_id):
    """
    Повторная печать чека по кнопке «Переpечать».

    Раньше здесь печатался только клиентский чек на одном принтере
    (XP-80) — кухня при повторной печати ничего не получала. Теперь
    используем ту же print_receipt_direct(), что и при обычной печати
    заказа — она уже печатает на всех трёх принтерах (клиентский XP-80
    + оба кухонных XP-80C (copy 1) и XP-80D).
    """
    order = get_object_or_404(Order, id=order_id)
    try:
        print_receipt_async(order)
        return JsonResponse({'ok': True, 'reprinted': True})
    except Exception as e:
        import traceback
        return JsonResponse({
            'error': f'Ошибка повторной печати: {e}',
            'trace': traceback.format_exc()
        }, status=500)


from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from .models import OrderItem, Employee

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from .models import OrderItem

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from .models import OrderItem

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from .models import OrderItem


import subprocess
import os

def announce_order(order):
    items = ", ".join([item.product.name for item in order.items.all()])
    text = f"Заказ номер {order.receipt_number}. {items}"

    # путь к sound.py внутри папки orders
    script_path = os.path.join(os.path.dirname(__file__), "sound.py")
    subprocess.Popen(["python", script_path, text])

import win32ui
from decimal import Decimal

# views.py
import json
from decimal import Decimal
import win32ui

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_GET
from django.db.models import Sum, F

from .models import Order, Product, OrderItem


from decimal import Decimal
import win32ui
import win32print
import pytz

from decimal import Decimal
import pytz
import win32ui
import win32print

from decimal import Decimal
import pytz
import win32ui
import win32print

from decimal import Decimal
import pytz
import win32ui
import win32print
from decimal import Decimal
import pytz
import win32ui
import win32print

def print_to_printer(
    printer_name,
    order_no,
    order_dt,
    items,
    kitchen=False,
    order_type="",
    operator_name="-",
    tz_name="Asia/Bishkek",
    recalc=False,
    previous_quantities=None,
    edit_ops=None,
):
    import win32ui
    import win32print
    from decimal import Decimal
    import pytz

    def to_local(dt):
        tz = pytz.timezone(tz_name)
        if getattr(dt, "tzinfo", None) is None:
            dt = pytz.utc.localize(dt)
        return dt.astimezone(tz)

    order_dt_local = to_local(order_dt)

    margin_left = 10
    line_h = 28
    x_name = margin_left
    x_qty = margin_left + 250
    x_price = margin_left + 340
    x_total = margin_left + 440
    RIGHT_EDGE = margin_left + 560
    FULL_LINE = "=" * 60

    def draw_center(pdc, y, text, size=36, weight=800):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": weight})
        pdc.SelectObject(font_line)
        s = str(text)
        w, _ = pdc.GetTextExtent(s)
        x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
        pdc.TextOut(x_center, y, s)

    def draw_text(pdc, x, y, text, size=28, weight=800):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": weight})
        pdc.SelectObject(font_line)
        pdc.TextOut(x, y, str(text))

    def draw_right(pdc, y, text, x_right, size=28, weight=800):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": weight})
        pdc.SelectObject(font_line)
        s = str(text)
        w, _ = pdc.GetTextExtent(s)
        pdc.TextOut(x_right - w, y, s)

    def send_beep(printer_name_):
        try:
            hPrinter = win32print.OpenPrinter(printer_name_)
            hJob = win32print.StartDocPrinter(hPrinter, 1, ("Beep", None, "RAW"))
            win32print.StartPagePrinter(hPrinter)
            # ESC B n t → 3 сигнала по ~500 мс
            win32print.WritePrinter(hPrinter, b'\x1b\x42\x03\x05')
            win32print.EndPagePrinter(hPrinter)
            win32print.EndDocPrinter(hPrinter)
            win32print.ClosePrinter(hPrinter)
        except Exception as e:
            print(f"Ошибка Beep: {e}")

    # 🔹 Перенос длинных названий (касса, слева с колонками)
    def draw_row(pdc, y, name, qty, price, total):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": 28, "weight": 800})
        pdc.SelectObject(font_line)
        max_width = x_qty - x_name - 10
        text = str(name)

        tokens, buf = [], []
        for ch in text:
            if ch.isspace() or ch in "-()":
                if buf:
                    tokens.append("".join(buf)); buf = []
                tokens.append(ch)
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))

        lines, current, i = [], "", 0
        while i < len(tokens):
            tok = tokens[i]
            trial = current + tok
            w, _ = pdc.GetTextExtent(trial)
            if w <= max_width:
                current = trial
                i += 1
            else:
                if not current.strip():
                    cut = 1
                    while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                        cut += 1
                    part = tok[:cut-1] if cut > 1 else tok[:1]
                    lines.append(part)
                    rest = tok[len(part):]
                    if rest:
                        tokens[i] = rest
                    else:
                        i += 1
                else:
                    lines.append(current.strip())
                    current = ""
        if current.strip():
            lines.append(current.strip())

        for idx, line in enumerate(lines):
            pdc.TextOut(x_name, y, line)
            if idx == 0:
                pdc.TextOut(x_qty,   y, f"{int(qty)}")
                pdc.TextOut(x_price, y, f"{int(price)}")
                pdc.TextOut(x_total, y, f"{int(total)}")
            y += line_h

        return y

    # 🔹 Перенос длинных названий (кухня, центрирование)
    def draw_center_wrap(pdc, y, text, size=43, weight=800, max_width=RIGHT_EDGE - margin_left):
        font_line = win32ui.CreateFont({"name": "Consolas", "height": size, "weight": weight})
        pdc.SelectObject(font_line)
        s = str(text)

        tokens, buf = [], []
        for ch in s:
            if ch.isspace() or ch in "-()":
                if buf:
                    tokens.append("".join(buf)); buf = []
                tokens.append(ch)
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))

        lines, current, i = [], "", 0
        while i < len(tokens):
            tok = tokens[i]
            trial = current + tok
            w, _ = pdc.GetTextExtent(trial)
            if w <= max_width:
                current = trial
                i += 1
            else:
                if not current.strip():
                    cut = 1
                    while cut <= len(tok) and pdc.GetTextExtent(tok[:cut])[0] <= max_width:
                        cut += 1
                    part = tok[:cut-1] if cut > 1 else tok[:1]
                    lines.append(part)
                    rest = tok[len(part):]
                    if rest:
                        tokens[i] = rest
                    else:
                        i += 1
                else:
                    lines.append(current.strip())
                    current = ""
        if current.strip():
            lines.append(current.strip())

        for line in lines:
            w, _ = pdc.GetTextExtent(line)
            x_center = (RIGHT_EDGE - margin_left) // 2 - w // 2 + margin_left
            pdc.TextOut(x_center, y, line)
            y += size  # шаг вниз равен высоте шрифта

        return y

    pdc = None
    started_doc = False
    started_page = False

    try:
        pdc = win32ui.CreateDC()
        pdc.CreatePrinterDC(printer_name)
        doc_type = "Кухонный чек" if kitchen else "Клиентский чек"
        pdc.StartDoc(f"{doc_type} №{order_no}")
        started_doc = True
        pdc.StartPage()
        started_page = True

        # ===== КУХНЯ =====
        if kitchen:
            excluded_categories = {
                "чай кофе",
                "горячие напитки",
                "напитки",
                "соус",
                "макаронсы",
            }
            kitchen_items = []

            for it in items:
                prod = getattr(it, "product", None)
                if not prod:
                    continue

                category = getattr(prod, "category", None)
                cat_name = (category or "").strip().lower()
                name = getattr(prod, "name", "") or "Без названия"
                qty_current = int(getattr(it, "quantity", 0) or 0)

                # Отбрасываем исключаемые категории
                if cat_name in excluded_categories:
                    continue

                if qty_current > 0:
                    kitchen_items.append((name, qty_current))

            if not kitchen_items:
                return

            # Звуковой сигнал
            if printer_name != "XP-80D":  # отключаем Beep для второго принтера
                send_beep(printer_name)

            y = 0
            draw_center(pdc, y, "КУХНЯ", size=48); y += 60
            draw_center(pdc, y, f"{order_type}", size=54); y += 65
            draw_center(pdc, y, f"ЗАКАЗ №{order_no}", size=64); y += 60
            draw_center(pdc, y, order_dt_local.strftime("%d.%m.%Y %H:%M"), size=36); y += 45
            draw_center(pdc, y, FULL_LINE, size=32); y += 40

            # Печать блюд с переносом и центрированием
            for name, qty in kitchen_items:
                y = draw_center_wrap(pdc, y, f"{name} × {qty}", size=43)
                y += 10  # небольшой дополнительный отступ между блюдами

            return

        # ===== КАССА =====
        y = 0
        draw_center(pdc, y, f"ЗАКАЗ №{order_no}", size=60); y += 70
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        from .models import get_setting as _gs
        draw_center(pdc, y, (_gs("brand_name", "Bilal Fried Chicken") or "Bilal Fried Chicken").upper(), size=36); y += 40
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h

        draw_text(pdc, x_name, y, f"Оператор: {operator_name}", size=28); y += line_h
        draw_text(pdc, x_name, y, order_dt_local.strftime("%Y.%m.%d %H:%M:%S"), size=28); y += line_h

        draw_text(pdc, x_name, y, "Наименование", size=28)
        draw_text(pdc, x_qty, y, "К-во", size=28)
        draw_text(pdc, x_price, y, "Цена", size=28)
        draw_text(pdc, x_total, y, "Сумма", size=28); y += line_h
        draw_text(pdc, x_name, y, FULL_LINE, size=28); y += line_h

        total_sum = Decimal("0")
        for it in items:
            qty = Decimal(getattr(it, "quantity", 0) or 0)
            price = Decimal(
                getattr(it, "price", None) or
                getattr(getattr(it, "product", None), "price", 0) or 0
            )
            line_total = price * qty
            total_sum += line_total

            name = getattr(getattr(it, "product", None), "name", "Без названия")
            y = draw_row(pdc, y, name, qty, price, line_total)

        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        draw_text(pdc, x_name, y, "ИТОГО:", size=72)
        draw_right(pdc, y, f"{int(total_sum)} сом", RIGHT_EDGE, size=72); y += 80

        draw_center(pdc, y, f"{order_type}", size=48); y += 60
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h
        draw_center(pdc, y, "Оплата: Наличные", size=28); y += line_h
        draw_center(pdc, y, "Спасибо за покупку!", size=36); y += 40
        draw_center(pdc, y, FULL_LINE, size=28); y += line_h

    except Exception as e:
        print(f"Ошибка печати ({'кухня' if kitchen else 'касса'}): {e}")
    finally:
        # Аккуратное закрытие страницы/документа/контекста печати
        try:
            if pdc is not None and started_page:
                pdc.EndPage()
        except Exception:
            pass
        try:
            if pdc is not None and started_doc:
                pdc.EndDoc()
        except Exception:
            pass
        try:
            if pdc is not None:
                pdc.DeleteDC()
        except Exception:
            pass


# ===== Хелперы =====


@require_POST
def print_cancelled_receipt(request):
    import win32ui
    import win32print
    import json
    from collections import defaultdict
    from datetime import datetime, time

    now = get_bishkek_now()  # доверенное время (не системные часы моноблока)

    # Принимаем JSON или form-data
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body.decode("utf-8"))
        except Exception:
            return JsonResponse({"ok": False, "error": "Невалидный JSON"})
    else:
        data = request.POST or request.GET

    # Диапазон
    start_date = data.get("start")
    end_date   = data.get("end")
    start_time = data.get("start_time")
    end_time   = data.get("end_time")

    if start_date and end_date and start_time and end_time:
        try:
            start_dt = timezone.make_aware(datetime.strptime(f"{start_date} {start_time}", "%Y-%m-%d %H:%M"))
            end_dt   = timezone.make_aware(datetime.strptime(f"{end_date} {end_time}", "%Y-%m-%d %H:%M"))
        except Exception:
            # fallback на дефолтный диапазон
            today = now.date()
            start_dt = timezone.make_aware(datetime.combine(today, time(7, 0)))
            end_dt   = timezone.make_aware(datetime.combine(today, time(5, 0))) + timezone.timedelta(days=1)
    else:
        # дефолтный диапазон: 7:00 до 5:00 следующего дня
        today = now.date()
        start_dt = timezone.make_aware(datetime.combine(today, time(7, 0)))
        end_dt   = timezone.make_aware(datetime.combine(today, time(5, 0))) + timezone.timedelta(days=1)

    # Выборка отмен
    cancelled_orders = Order.objects.filter(
        cancelled=True,
        cancelled_at__range=(start_dt, end_dt)
    )
    cancelled_items = OrderItem.objects.filter(
        cancelled=True,
        cancelled_at__range=(start_dt, end_dt)
    )

    # Группировка блюд по заказу
    items_by_order = defaultdict(list)
    for it in cancelled_items:
        items_by_order[it.order_id].append(it)

    # Печать
    printer_name = "XP-80"
    pdc = win32ui.CreateDC()
    pdc.CreatePrinterDC(printer_name)
    pdc.StartDoc("Отменённые заказы и блюда")
    pdc.StartPage()

    font = win32ui.CreateFont({"name": "Consolas", "height": 28, "weight": 800})
    pdc.SelectObject(font)

    x = 0
    line_h = 30
    y = 0

    def draw(text):
        nonlocal y
        pdc.TextOut(x, y, str(text))
        y += line_h

    # Заголовок и период
    draw("=== ОТМЕНЫ ===")
    draw(f"{timezone.localtime(start_dt).strftime('%Y.%m.%d %H:%M:%S')} - {timezone.localtime(end_dt).strftime('%Y.%m.%d %H:%M:%S')}")
    draw("----------------------------------")

    printed_ids = set()

    # Раздел: отменённые заказы
    draw("Отменённые заказы:")
    for order in cancelled_orders:
        cashier_name = getattr(order.cancelled_by, 'name', '-') if order.cancelled_by else '-'
        order_time = timezone.localtime(order.cancelled_at).strftime('%Y.%m.%d %H:%M:%S') if order.cancelled_at else '-'

        draw(f"Заказ №{order.receipt_number or order.id} — {int(order.total or 0)} сом")
        draw(f"Оператор: {cashier_name}")
        draw(f"Время отмены: {order_time}")

        # Позиции внутри заказа
        for it in items_by_order.get(order.id, []):
            it_name = getattr(it.product, 'name', 'Неизвестно')
            qty = it.original_quantity or it.quantity or 0
            amount = int((it.price or 0) * qty)
            it_cashier = getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-'
            it_time = timezone.localtime(it.cancelled_at).strftime('%Y.%m.%d %H:%M:%S') if it.cancelled_at else '-'

            draw(f"{it_name} x{qty} — {amount} сом")
            draw(f"Оператор: {it_cashier}")
            draw(f"Время отмены: {it_time}")

        printed_ids.add(order.id)
        draw("----------------------------------")

    # Раздел: блюда без отменённого заказа
    orphan_items = [it for it in cancelled_items if it.order_id not in printed_ids]
    if orphan_items:
        draw("Блюда без отменённого заказа:")
        for it in orphan_items:
            it_name = getattr(it.product, 'name', 'Неизвестно')
            qty = it.original_quantity or it.quantity or 0
            amount = int((it.price or 0) * qty)
            it_cashier = getattr(it.cancelled_by, 'name', '-') if it.cancelled_by else '-'
            it_time = timezone.localtime(it.cancelled_at).strftime('%Y.%m.%d %H:%M:%S') if it.cancelled_at else '-'

            draw(f"{it_name} x{qty} — {amount} сом")
            draw(f"Оператор: {it_cashier}")
            draw(f"Время отмены: {it_time}")
        draw("----------------------------------")

    # Итог
    draw(f"Всего отменённых заказов: {cancelled_orders.count()}")
    draw(f"Всего отменённых блюд: {cancelled_items.count()}")

    pdc.EndPage()
    pdc.EndDoc()
    pdc.DeleteDC()

    return JsonResponse({"ok": True, "printed": True})


from django.views.decorators.csrf import csrf_exempt
from django.http import JsonResponse
from .models import Order

@csrf_exempt
@require_cashier
def mark_delivery(request, order_id):
    if request.method == "POST":
        try:
            order = Order.objects.get(id=order_id)
            order.order_type = "delivery"   # ✅ правильное поле
            order.save()
            return JsonResponse({"ok": True})
        except Order.DoesNotExist:
            return JsonResponse({"ok": False, "error": "Заказ не найден"}, status=404)
    return JsonResponse({"ok": False}, status=400)


# views.py

def kitchen_screen(request):
    today = get_bishkek_now().replace(hour=0, minute=0, second=0, microsecond=0)

    cooking_orders = Order.objects.filter(
        status='pending',
        cancelled=False,
        order_time__gte=today
    ).order_by('order_time')

    called_orders = Order.objects.filter(
        status='called',
        cancelled=False,
        order_time__gte=today
    ).order_by('order_time')

    return render(request, 'kitchen_screen.html', {
        'cooking_orders': cooking_orders,
        'ready_orders': called_orders,
    })


@csrf_exempt
@require_POST
def update_dish_order(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({'status': 'error', 'error': 'Invalid JSON'}, status=400)

    category = data.get('category')
    order = data.get('order', [])
    if not category or not order:
        return JsonResponse({'status': 'error', 'error': 'category и order обязательны'}, status=400)

    for index, dish_id in enumerate(order):
        Product.objects.filter(id=dish_id, category=category).update(order=index)
    return JsonResponse({'status': 'ok'})


@csrf_exempt
@require_POST
def update_category_order(request):
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({'status': 'error', 'error': 'Invalid JSON'}, status=400)

    order = data.get('order', [])
    if not order:
        return JsonResponse({'status': 'error', 'error': 'order обязателен'}, status=400)

    for index, name in enumerate(order):
        CategoryOrder.objects.update_or_create(name=name, defaults={'order': index})
    return JsonResponse({'status': 'ok'})

from django.db.models import Sum
from django.shortcuts import render
from django.utils import timezone
from .models import OrderItem


from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST
from django.core.cache import cache as call_debounce_cache

from .sound import announce, announce_en
from .models import Order


# Минимальный интервал между повторными вызовами ОДНОГО И ТОГО ЖЕ заказа.
# Защищает от гонки, если кассир кликает очень быстро или заказ открыт
# в двух вкладках/на двух устройствах одновременно.
CALL_DEBOUNCE_SECONDS = 2


def order_call(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    lock_key = f"order_call_lock:{order_id}"
    # cache.add() атомарно ставит ключ, только если его ещё нет —
    # это и есть защита от параллельных вызовов одного заказа.
    if not call_debounce_cache.add(lock_key, True, timeout=CALL_DEBOUNCE_SECONDS):
        num = order.receipt_number or order.id
        return JsonResponse({"ok": True, "order": num, "skipped": True})

    try:
        order.status = 'called'
        order.save(update_fields=['status'])

        num = order.receipt_number or order.id
        # announce() теперь только кладёт фразу в очередь и сразу возвращается —
        # реальное воспроизведение делает один выделенный поток в sound.py,
        # поэтому параллельные запросы больше не бьются за аудио-устройство.
        announce(num)

        return JsonResponse({"ok": True, "order": num})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


def call_order_english(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    lock_key = f"order_call_en_lock:{order_id}"
    if not call_debounce_cache.add(lock_key, True, timeout=CALL_DEBOUNCE_SECONDS):
        num = order.receipt_number or order.id
        return JsonResponse({"ok": True, "order": num, "skipped": True})

    try:
        order.status = 'called'
        order.save(update_fields=['status'])

        num = order.receipt_number or order.id
        announce_en(num)

        return JsonResponse({"ok": True, "order": num})
    except Exception as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=500)


from django.shortcuts import render


import subprocess
from django.http import JsonResponse

def exit_kiosk(request):
    # Закрывать браузер можно только с самого моноблока, не из сети.
    if not is_local_request(request):
        return JsonResponse({'error': 'forbidden'}, status=403)
    try:
        subprocess.run(["taskkill", "/IM", "chrome.exe", "/F"], check=True)
        return JsonResponse({"status": "ok"})
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)

import os
from django.http import JsonResponse, HttpResponse
from django.conf import settings
from .models import Order

AUDIO_DIR = os.path.join(settings.BASE_DIR, "audio_cache")

def call_order_kz(request, order_id):
    order = Order.objects.filter(id=order_id).first()
    if not order:
        return JsonResponse({"ok": False, "error": "Заказ не найден"}, status=404)

    num = order.receipt_number
    filename = os.path.join(AUDIO_DIR, f"zakaz{num}.mp3")

    if not os.path.exists(filename):
        return JsonResponse({"ok": False, "error": f"Файл zakaz{num}.mp3 не найден"}, status=404)

    with open(filename, "rb") as f:
        response = HttpResponse(f.read(), content_type="audio/mpeg")
        response["Content-Disposition"] = f'inline; filename="zakaz{num}.mp3"'
        return response


# ===== Проверка состояния системы (для удалённой диагностики) =====
APP_VERSION = "2026.11.06"   # менять при каждой выкладке обновления
REQUIRED_PRINTERS = ["XP-80", "XP-80C (copy 1)"]  # XP-80D не используется

def health(request):
    """Открывать на самом моноблоке: http://localhost:8000/health/
    Показывает версию, базу, время и видны ли все три принтера по именам."""
    if not is_local_request(request):
        return JsonResponse({'error': 'forbidden'}, status=403)

    info = {'version': APP_VERSION}

    try:
        info['orders_in_db'] = Order.objects.count()
        info['db'] = 'ok'
    except Exception as e:
        info['db'] = f'ошибка: {e}'

    try:
        from .trusted_time import is_time_trusted, clock_drift_seconds
        info['time_synced'] = bool(is_time_trusted())
        info['clock_drift_seconds'] = clock_drift_seconds()
    except Exception as e:
        info['time_synced'] = f'ошибка: {e}'

    try:
        import win32print
        found = [p[2] for p in win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]
        info['printers_found'] = found
        info['printers_missing'] = [n for n in REQUIRED_PRINTERS if n not in found]
    except Exception as e:
        info['printers_found'] = f'не удалось получить список: {e}'

    info['ok'] = (info.get('db') == 'ok' and not info.get('printers_missing'))
    return JsonResponse(info, json_dumps_params={'ensure_ascii': False})


# ===================== Касса: смена, наличные, X/Z-отчёты (ФПО) =====================
import json as _json
from . import fiscal as _fiscal


def _current_emp(request):
    return Employee.objects.filter(id=request.session.get("employee_id")).first()


@csrf_exempt
def x_report_view(request):
    """X-отчёт (без гашения) — срез открытой смены, смену не закрывает."""
    data = _fiscal.x_report()
    if not data:
        return JsonResponse({"ok": False, "error": "Нет открытой смены"})
    title = "X-ОТЧЁТ (без гашения)"
    print_report(title, _report_lines(data, title))
    return JsonResponse({"ok": True, "report": data})


@csrf_exempt
@admin_pin_required
def z_report_view(request):
    """Z-отчёт (с гашением) — закрывает смену, фискальный документ в ГНС."""
    data = _fiscal.z_report(by=_current_emp(request))
    if not data:
        return JsonResponse({"ok": False, "error": "Нет открытой смены"})
    title = "Z-ОТЧЁТ (смена закрыта)"
    print_report(title, _report_lines(data, title))
    return JsonResponse({"ok": True, "report": data})


@csrf_exempt
@admin_pin_required
def z_copy_view(request):
    """Копия последнего Z-отчёта."""
    data = _fiscal.last_z_report()
    if not data:
        return JsonResponse({"ok": False, "error": "Z-отчётов ещё не было"})
    title = "КОПИЯ Z-ОТЧЁТА"
    print_report(title, _report_lines(data, title))
    return JsonResponse({"ok": True, "report": data})


def _cash_body(request):
    try:
        body = _json.loads(request.body.decode("utf-8")) if request.body else {}
    except Exception:
        body = {}
    return body.get("amount"), (body.get("note") or "")


def _print_cash(title, r, emp, note):
    sep = "-" * REPORT_WIDTH
    lines = [title, sep, _row("Сумма", str(r.total))]
    if emp:
        lines.append(_row("Кассир", emp.name))
    if note:
        lines.append("Прим.: " + str(note)[:40])
    print_report(title, lines)


@csrf_exempt
@admin_pin_required
def cash_in_view(request):
    """Внесение наличных."""
    amount, note = _cash_body(request)
    emp = _current_emp(request)
    try:
        r = _fiscal.cash_in(amount, by=emp, note=note)
    except (ValueError, TypeError, InvalidOperation):
        return JsonResponse({"ok": False, "error": "Неверная сумма"})
    _print_cash("ВНЕСЕНИЕ НАЛИЧНЫХ", r, emp, note)
    return JsonResponse({"ok": True, "id": r.id, "total": str(r.total)})


@csrf_exempt
@admin_pin_required
def cash_out_view(request):
    """Изъятие наличных."""
    amount, note = _cash_body(request)
    emp = _current_emp(request)
    try:
        r = _fiscal.cash_out(amount, by=emp, note=note)
    except (ValueError, TypeError, InvalidOperation):
        return JsonResponse({"ok": False, "error": "Неверная сумма"})
    _print_cash("ИЗЪЯТИЕ НАЛИЧНЫХ", r, emp, note)
    return JsonResponse({"ok": True, "id": r.id, "total": str(r.total)})


# ===================== Печать кассовых отчётов и операций с наличными =====================
import threading as _threading

REPORT_PRINTER = "XP-80"      # тот же термопринтер, что и для чеков
REPORT_WIDTH = 32             # ширина строки (символов) для выравнивания сумм


def _row(label, value):
    """Строка 'метка .... значение' шириной REPORT_WIDTH."""
    label, value = str(label), str(value)
    space = REPORT_WIDTH - len(label) - len(value)
    if space < 1:
        space = 1
    return f"{label}{' ' * space}{value}"


def _report_lines(d, title):
    """Собирает текст X/Z-отчёта (d — словарь из fiscal.x_report/z_report)."""
    sep = "-" * REPORT_WIDTH
    lines = [title, sep]
    lines.append(_row(f"Смена №{d.get('shift', '')}", d.get("cashier", "") or ""))
    if d.get("status"):
        lines.append("Статус: " + ("открыта" if d["status"] == "open" else "закрыта"))
    lines += [
        sep,
        _row("Продажи:", d.get("sales", "0")),
        _row("  наличные", d.get("sales_cash", "0")),
        _row("  карта", d.get("sales_card", "0")),
        _row("  чеков", d.get("sales_count", 0)),
        _row("Возвраты:", d.get("returns", "0")),
        _row("  наличные", d.get("returns_cash", "0")),
        _row("  карта", d.get("returns_card", "0")),
        _row("  шт", d.get("returns_count", 0)),
        sep,
        _row("Внесения", d.get("cash_in", "0")),
        _row("Изъятия", d.get("cash_out", "0")),
        _row("Наличные в кассе", d.get("cash_drawer", "0")),
        sep,
        _row("ИТОГО (прод-возвр)", d.get("net", "0")),
    ]
    if d.get("fiscal"):
        lines.append("Фискальный документ: да")
    return lines


def print_report(title, lines, printer=REPORT_PRINTER):
    """Печатает текстовый отчёт на термопринтере. Не роняет вызвавшего: если
    принтера нет или драйвер недоступен — просто пишет в лог (данные всё равно
    показываются на экране)."""
    def _job():
        try:
            import win32ui
            from datetime import datetime
            import pytz
            now = datetime.now(pytz.timezone("Asia/Bishkek")).strftime("%d.%m.%Y %H:%M")

            pdc = win32ui.CreateDC()
            pdc.CreatePrinterDC(printer)
            pdc.StartDoc(title)
            pdc.StartPage()

            font_head = win32ui.CreateFont({"name": "Consolas", "height": 34, "weight": 800})
            font = win32ui.CreateFont({"name": "Consolas", "height": 26, "weight": 600})

            x, y, lh = 10, 10, 30
            from .models import get_setting as _gs
            _brand = _gs("brand_name", "Bilal Fried Chicken") or "Bilal Fried Chicken"
            _org = _gs("org_name", "")
            _inn = _gs("org_inn", "")
            pdc.SelectObject(font_head)
            pdc.TextOut(x, y, _brand); y += 40
            pdc.SelectObject(font)
            if _org:
                pdc.TextOut(x, y, _org); y += lh
            if _inn:
                pdc.TextOut(x, y, f"ИНН: {_inn}"); y += lh
            pdc.TextOut(x, y, now); y += lh

            for ln in lines:
                pdc.TextOut(x, y, str(ln)); y += lh

            y += lh
            pdc.TextOut(x, y, " "); y += lh  # отступ перед обрезкой
            pdc.EndPage()
            pdc.EndDoc()
        except Exception as e:
            print(f"[report-print] не удалось напечатать '{title}': {e}")

    _threading.Thread(target=_job, daemon=True, name="report-print").start()


def edit_order(request, order_id):
    """Просмотр содержимого пробитого заказа (только чтение). Добавление/отмена/
    удаление позиций убраны; действие здесь — оформить возврат (через ФПО)."""
    order = get_object_or_404(Order, id=order_id)
    items = order.items.filter(cancelled=False, quantity__gt=0).select_related('product')
    return render(request, 'edit_order.html', {'order': order, 'items': items})


# ========================= МАСТЕР ПЕРВОГО ЗАПУСКА =========================
from .models import SETUP_FIELDS, SETUP_REQUIRED, is_setup_done, get_config, set_setting

# Раскладка мастера: секции и тип поля (для подсказок/валидации на фронте).
SETUP_LAYOUT = [
    ("Бренд для печати", [("brand_name", "text")]),
    ("Организация", [("org_name", "text"), ("org_inn", "text"), ("tax_mode", "text")]),
    ("Торговая точка", [("point_name", "text"), ("point_address", "text")]),
    ("ККМ / касса", [("kkm_reg_number", "text"), ("kkm_serial", "text"), ("kassa_number", "number")]),
    ("Налоги", [("is_vat_payer", "bool"), ("vat_rate", "number"), ("sales_tax_rate", "number")]),
    ("Принтеры", [("printer_cash", "text"), ("printer_kitchen", "text")]),
    ("Связь с ГНС/ОФД (можно позже)", [("ofd_url", "text"), ("ofd_key", "password")]),
]


def _setup_sections(values):
    """Готовит секции для шаблона: [(заголовок, [(key,label,value,type,required)])]."""
    labels = {k: v[0] for k, v in SETUP_FIELDS.items()}
    out = []
    for title, items in SETUP_LAYOUT:
        rows = []
        for key, ftype in items:
            rows.append((key, labels.get(key, key), values.get(key, ''), ftype, key in SETUP_REQUIRED))
        out.append((title, rows))
    return out


def setup_view(request):
    """Мастер первичной настройки кассы. Показывается, пока не выставлен
    setup_done=1. Собирает реквизиты организации/точки/ККМ, создаёт
    администратора (PIN) и открывает кассу."""
    from django.shortcuts import redirect

    # Уже настроено — второй раз не пускаем (правка — через админку).
    if is_setup_done():
        return redirect('/menu/')

    labels = {k: v[0] for k, v in SETUP_FIELDS.items()}

    if request.method == 'POST':
        values = {}
        for key in SETUP_FIELDS:
            if key == 'setup_done':
                continue
            values[key] = (request.POST.get(key) or '').strip()

        admin_name = (request.POST.get('admin_name') or '').strip()
        admin_pin = (request.POST.get('admin_pin') or '').strip()

        errors = []
        for key in SETUP_REQUIRED:
            if not values.get(key):
                errors.append(f"Заполните поле «{labels[key]}»")
        if not admin_name:
            errors.append("Укажите имя администратора")
        if not admin_pin or not admin_pin.isdigit():
            errors.append("PIN администратора должен состоять из цифр")
        elif Employee.objects.filter(pin=admin_pin).exclude(role__iexact='админ').exists():
            errors.append("Такой PIN уже занят другим сотрудником")

        if errors:
            ctx = {
                'sections': _setup_sections(values),
                'admin_name': admin_name, 'admin_pin': admin_pin,
                'errors': errors,
            }
            return render(request, 'setup.html', ctx)

        # Сохраняем реквизиты
        for key, val in values.items():
            set_setting(key, val)

        # Создаём/обновляем администратора
        emp = Employee.objects.filter(pin=admin_pin, role__iexact='админ').first()
        if emp:
            emp.name = admin_name
            emp.save()
        else:
            Employee.objects.create(name=admin_name, pin=admin_pin, role='админ')

        set_setting('setup_done', '1')
        return redirect('/menu/')

    # GET — показываем форму с текущими значениями/дефолтами
    ctx = {
        'sections': _setup_sections(get_config()),
        'admin_name': '', 'admin_pin': '', 'errors': [],
    }
    return render(request, 'setup.html', ctx)
