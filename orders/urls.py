from django.urls import path
from . import views
import os
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

@csrf_exempt
def shutdown(request):
    # Выключать сервер можно только с самого моноблока. Раньше этот адрес
    # был открыт всем в сети: любой телефон или гость в Wi-Fi мог открыть
    # /shutdown/ и остановить кассу.
    if not views.is_local_request(request):
        return JsonResponse({"error": "forbidden"}, status=403)
    os._exit(0)  # мгновенно завершает сервер


urlpatterns = [
    # главное меню
    path('menu/', views.menu, name='menu'),

    # оформление заказа
    path('orders/submit/', views.submit_order, name='submit_order'),

    # мастер первого запуска
    path('setup/', views.setup_view, name='setup'),

    # список заказов
    path('orders/', views.orders_list, name='orders_list'),

    # просмотр содержимого пробитого заказа (только чтение, внутри — возврат)
    path('orders/<int:order_id>/edit/', views.edit_order, name='edit_order'),

    # смена статуса заказа на "Готово"
    path('orders/<int:order_id>/ready/', views.mark_order_ready, name='mark_order_ready'),

    # печать чека (основной маршрут)
    path('orders/<int:order_id>/receipt/', views.print_receipt_view, name='print_receipt'),

    # печать чека (альтернативный маршрут для совместимости)
    path('orders/receipt/<int:order_id>/', views.print_receipt_view, name='print_receipt_alt'),

    # отчёты
    path('reports/', views.reports, name='reports'),
    path('report/by-date/', views.report_by_date, name='report_by_date'),

    # получение ID сотрудника по PIN
    path('employee/get-id/', views.get_employee_id, name='get_employee_id'),

    # выход
    path('logout/', views.logout, name='logout'),

    # отчёт по чеку
    path('report/receipt/', views.report_receipt, name='report_receipt'),

    # отмена заказа (целиком) и отмена позиции — заказ после создания не редактируется,
    # но ошибочный заказ/позицию можно отменить (с правами).
    path('orders/<int:order_id>/cancel/', views.cancel_order, name='cancel_order'),
    path('order-items/<int:item_id>/cancel/', views.cancel_order_item, name='cancel_order_item'),

    # возврат заказа через ФПО (заменяет «отмену» в интерфейсе кассы)
    path('orders/<int:order_id>/return/', views.return_order, name='return_order'),

    # переключение оплаты
    path("orders/<int:order_id>/toggle-paid/", views.toggle_paid, name="toggle_paid"),

    # повторная печать чека
    path('orders/<int:order_id>/receipt/reprint/', views.order_receipt_reprint, name='order_receipt_reprint'),
    path('orders/<int:order_id>/receipt/reprint2/', views.reprint_receipt_view, name='reprint_receipt_view'),

    # вызов заказа
    path('orders/<int:order_id>/call/', views.order_call, name='order_call'),
    path("orders/<int:order_id>/call-english/", views.call_order_english, name="call_order_english"),
    path("orders/<int:order_id>/call_kz/", views.call_order_kz, name="call_order_kz"),

    # печать чека отмены
    path("print/cancelled/", views.print_cancelled_receipt, name="print_cancelled_receipt"),

    # доставка
    path("orders/<int:order_id>/delivery/", views.mark_delivery, name="mark_delivery"),

    # кухонный экран
    path('kitchen/', views.kitchen_screen, name='kitchen_screen'),

    # порядок блюд/категорий (drag-and-drop в меню)
    path('update-dish-order/', views.update_dish_order, name='update_dish_order'),
    path('update-category-order/', views.update_category_order, name='update_category_order'),

    # Касса: смена, наличные, X/Z-отчёты (на базе ФПО)
    path('kassa/x/', views.x_report_view, name='x_report'),
    path('kassa/z/', views.z_report_view, name='z_report'),
    path('kassa/z/copy/', views.z_copy_view, name='z_report_copy'),
    path('kassa/cash-in/', views.cash_in_view, name='cash_in'),
    path('kassa/cash-out/', views.cash_out_view, name='cash_out'),

    # выход из киоска / завершение / проверка
    path("exit_kiosk", views.exit_kiosk, name="exit_kiosk"),
    path("shutdown/", shutdown),
    path("health/", views.health, name="health"),
]
