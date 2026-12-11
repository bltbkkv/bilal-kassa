from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.core.exceptions import ValidationError
from .trusted_time import get_true_now_utc

# Должности по умолчанию, которые предлагаются в выпадающем списке при создании
# сотрудника (см. админку). Это не жёсткие роли в логике — просто подсказки для
# выбора; можно вписать и свою. Значения в нижнем регистре, т.к. роль
# нормализуется при сохранении, а проверки доступа сравнивают с нижним регистром.
DEFAULT_ROLES = ["кассир", "админ"]


class Employee(models.Model):
    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Имя")
    role = models.CharField(max_length=50, null=True, blank=True, default='кассир',
                            verbose_name="Должность")
    pin = models.CharField(max_length=10, null=True, blank=True, verbose_name="PIN-код")
    user = models.OneToOneField(User, on_delete=models.CASCADE, null=True, blank=True)  # исправил импорт

    class Meta:
        db_table = "employee"
        verbose_name = "Сотрудник"
        verbose_name_plural = "Сотрудники"

    def __str__(self):
        return f"{self.name} ({self.role})"

    def save(self, *args, **kwargs):
        # Нормализуем роль: убираем лишние пробелы и приводим к нижнему
        # регистру. Весь остальной код (проверки вида role == "админ" в
        # шаблонах и views) сравнивает именно с нижним регистром, поэтому
        # без этой нормализации "Админ"/"АДМИН"/" админ " считались бы
        # другой ролью и молча теряли админские возможности в интерфейсе.
        if self.role:
            self.role = self.role.strip().lower()
        super().save(*args, **kwargs)


from django.core.exceptions import ValidationError

from django.core.exceptions import ValidationError
from django.db import models

class Product(models.Model):
    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100, null=True, blank=True, verbose_name="Название")
    category = models.CharField(max_length=50, null=True, blank=True, verbose_name="Категория")
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, verbose_name="Цена")
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Себестоимость")
    created_at = models.DateTimeField(null=True, verbose_name="Дата создания")
    is_active = models.BooleanField(default=True, verbose_name="Показывать в меню")
    print_on_kitchen = models.BooleanField(default=True, verbose_name="Печатать на кухонном чеке")

    ingredient_type = models.CharField(
        max_length=50,
        choices=[
            ('lavash_m', 'M-лаваш'),
            ('lavash_l', 'Л-лаваш'),
            ('lavash_s', 'Сырный лаваш'),
            ('bun', 'Булочка'),
            ('strips', 'Стрипсы'),
            ('wings', 'Крылышки'),
        ],
        null=True, blank=True,
        verbose_name="Тип ингредиента (для учёта остатков)",
    )
    ingredient_usage = models.DecimalField(
        max_digits=5, decimal_places=2, default=1,
        help_text="Сколько единиц ингредиента расходуется на одну порцию",
        verbose_name="Расход ингредиента на порцию",
    )
    order = models.PositiveIntegerField(default=0, help_text="Порядок отображения внутри категории", verbose_name="Порядок")

    class Meta:
        db_table = "products"
        verbose_name = "Блюдо"
        verbose_name_plural = "Блюда"

    def __str__(self):
        return f"{self.name} — {self.price} сом (себестоимость: {self.cost_price} сом, прибыль: {self.profit_per_unit()} сом)"

    def profit_per_unit(self):
        if not self.price:
            return 0
        return round(self.price - (self.cost_price or 0), 2)

    def _normalize_category(self):
        """Убирает лишние пробелы и приводит категорию к уже существующему
        написанию без учёта регистра. Если категория "Напитки" уже есть в
        базе, ввод "напитки"/"НАПИТКИ"/"  напитки " автоматически
        превращается в то же самое "Напитки" — вместо создания фактически
        новой, отдельной категории."""
        if not self.category:
            return
        self.category = self.category.strip()
        if not self.category:
            return
        existing = (
            Product.objects
            .filter(category__iexact=self.category)
            .exclude(pk=self.pk)
            .exclude(category=self.category)  # уже точное совпадение — трогать нечего
            .values_list('category', flat=True)
            .first()
        )
        if existing:
            self.category = existing

    def clean(self):
        self._normalize_category()

        # Ограничение на количество уникальных категорий (только активные),
        # сравнение без учёта регистра — иначе "Напитки" и "напитки"
        # считались бы двумя разными категориями и лимит легко обходился.
        categories = (
            Product.objects.filter(is_active=True)
            .exclude(pk=self.pk)
            .values_list('category', flat=True)
            .distinct()
        )
        normalized_existing = {c.strip().lower() for c in categories if c}
        is_new_category = bool(self.category) and self.category.strip().lower() not in normalized_existing
        if not self.pk and is_new_category and len(normalized_existing) >= 12:
            raise ValidationError("Нельзя создать больше 12 категорий")

        # Ограничение на количество блюд внутри одной категории (только активные)
        if not self.pk and self.category and Product.objects.filter(
            category__iexact=self.category, is_active=True
        ).count() >= 100:
            raise ValidationError(f"В категории «{self.category}» нельзя создать больше 100 блюд")

    def save(self, *args, **kwargs):
        # Гарантируем нормализацию категории даже если объект создаётся
        # в обход admin-формы (скриптом, из shell, через будущий API) —
        # там full_clean()/clean() Django не вызывает автоматически.
        self._normalize_category()
        super().save(*args, **kwargs)




class Order(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Черновик'),  # клиент выбрал, но не оплатил
        ('pending_payment', 'Ожидает оплаты'),  # клиент показал номер чека кассиру
        ('paid', 'Оплачен'),  # кассир подтвердил оплату
        ('pending', 'Готовится'),
        ('called', 'Вызван'),
        ('ready', 'Готово'),
        ('cancelled', 'Отменён'),
    ]

    ORDER_TYPE_CHOICES = [
        ('here', 'Здесь'),
        ('takeaway', 'С собой'),
        ('delivery', 'Доставка'),
    ]

    id = models.AutoField(primary_key=True)
    employee = models.ForeignKey(
        'Employee',
        on_delete=models.SET_NULL,
        null=True,
        db_column="employee_id",
        related_name="orders"
    )
    total = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    order_time = models.DateTimeField(default=get_true_now_utc)
    cancelled = models.BooleanField(default=False)
    is_paid = models.BooleanField(default=True)
    note = models.CharField(max_length=200, null=True, blank=True)
    cancelled_by = models.ForeignKey(
        'Employee',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cancelled_orders"
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    receipt_number = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        db_column="status"
    )
    order_type = models.CharField(
        max_length=20,
        choices=ORDER_TYPE_CHOICES,
        default='here',
        db_column="order_type"
    )
    # ФПО: способ оплаты (попадает в фискальный чек) и факт возврата.
    PAYMENT_CHOICES = [('cash', 'Наличные'), ('card', 'Карта')]
    payment_method = models.CharField(max_length=10, choices=PAYMENT_CHOICES, default='cash', verbose_name="Оплата")
    returned = models.BooleanField(default=False, verbose_name="Возврат оформлен")
    returned_at = models.DateTimeField(null=True, blank=True, verbose_name="Время возврата")
    returned_by = models.ForeignKey(
        'Employee', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='returned_orders', verbose_name="Возврат оформил"
    )
    # Защита от двойного оформления: касса присылает уникальный токен на каждый
    # чек. Повторный запрос с тем же токеном (двойной тап, ретрай при потере
    # ответа) не создаёт второй заказ и не печатает повторно. NULL — без токена.
    client_token = models.CharField(
        max_length=64, null=True, blank=True, unique=True, default=None,
        verbose_name="Токен кассы (защита от дублей)"
    )

    class Meta:
        db_table = "orders"

    def __str__(self):
        return f"Заказ #{self.receipt_number} — {self.total} сом ({self.get_status_display()})"

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            last_order = Order.objects.order_by('-id').first()
            if last_order and last_order.receipt_number:
                self.receipt_number = (last_order.receipt_number % 40) + 1
            else:
                self.receipt_number = 1
        super().save(*args, **kwargs)



class OrderItem(models.Model):
    id = models.AutoField(primary_key=True)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        db_column="order_id",
        related_name="items"
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        db_column="product_id",
        related_name="order_items"
    )
    quantity = models.IntegerField(null=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    cancelled = models.BooleanField(default=False)
    cancelled_by = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL)
    cancelled_at = models.DateTimeField(null=True, blank=True)  # ⏱ время отмены
    created_at = models.DateTimeField(default=get_true_now_utc)
    options = models.JSONField(default=list, blank=True, null=True) # 🔹 добавлено поле для модификаторов ("без овощей")
    is_new = models.BooleanField(default=False)
    is_draft = models.BooleanField(default=False)
    original_quantity = models.IntegerField(default=0)

    def total_price(self):
        return (self.price or self.product.price) * (self.quantity or 0)

    def total_profit(self):
        sell_price = self.price or self.product.price
        cost_price = self.product.cost_price or 0
        return (sell_price - cost_price) * (self.quantity or 0)

    @property
    def line_total(self):
        return self.price * self.quantity

    class Meta:
        db_table = "order_items"


class Supply(models.Model):
    INGREDIENT_CHOICES = [
        ('lavash_m', 'M-лаваш'),
        ('lavash_l', 'Л-лаваш'),
        ('lavash_s', 'Сырный лаваш'),
        ('bun', 'Булочка'),
        ('strips', 'Стрипсы'),
        ('wings', 'Крылышки'),
    ]

    ingredient = models.CharField(max_length=50, choices=INGREDIENT_CHOICES)
    delivered_qty = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(default=get_true_now_utc)

    class Meta:
        db_table = "supplies"

    def __str__(self):
        return f"{self.get_ingredient_display()} — {self.delivered_qty}"

class DeletedItem(models.Model):
    id = models.AutoField(primary_key=True)
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        db_column="order_id",
        related_name="deleted_items"
    )
    product_name = models.CharField(max_length=100)  # название блюда
    quantity = models.IntegerField(default=1)
    reason = models.CharField(max_length=255, null=True, blank=True)  # причина удаления
    cashier = models.ForeignKey(
        Employee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="cashier_id",
        related_name="deleted_items"
    )
    deleted_at = models.DateTimeField(default=get_true_now_utc)

    class Meta:
        db_table = "deleted_items"

    def __str__(self):
        return f"{self.product_name} x{self.quantity} — удалено кассиром {self.cashier.name if self.cashier else '-'}"


class DrinkInventory(models.Model):
    product = models.OneToOneField(Product, on_delete=models.CASCADE, related_name='inventory')
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    def __str__(self):
        return f"{self.product.name}: {self.quantity}"

class DrinkMovement(models.Model):
    MOVEMENT_TYPES = (('in', 'Приход'), ('out', 'Расход'))
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='movements')
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    movement_type = models.CharField(max_length=3, choices=MOVEMENT_TYPES)
    created_at = models.DateTimeField(default=get_true_now_utc)
    order_item = models.ForeignKey('OrderItem', null=True, blank=True, on_delete=models.SET_NULL)
    note = models.CharField(max_length=255, blank=True, null=True)


class CategoryOrder(models.Model):
    """Порядок отображения категорий в меню. Category в Product — просто
    текстовое поле (не отдельная таблица), поэтому порядок хранится здесь,
    отдельно, без изменения структуры Product."""
    name = models.CharField(max_length=50, unique=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "category_order"
        ordering = ["order"]

    def __str__(self):
        return f"{self.name} ({self.order})"


class Shift(models.Model):
    """Кассовая смена. В пределах смены считаются X- и Z-отчёты.
    Открывается автоматически при первой операции, закрывается Z-отчётом."""
    STATUS_CHOICES = [('open', 'Открыта'), ('closed', 'Закрыта')]
    number = models.PositiveIntegerField(default=1, verbose_name="Номер смены")
    cashier = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, verbose_name="Открыл")
    opened_at = models.DateTimeField(default=get_true_now_utc, verbose_name="Открыта")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="Закрыта")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='open', verbose_name="Статус")

    class Meta:
        db_table = "shifts"
        ordering = ["-id"]
        verbose_name = "Смена"
        verbose_name_plural = "Смены"

    def __str__(self):
        return f"Смена №{self.number} ({self.get_status_display()})"

    def save(self, *args, **kwargs):
        if not self.pk and (self.number is None or self.number == 1):
            last = Shift.objects.order_by("-number").first()
            self.number = (last.number + 1) if last else 1
        super().save(*args, **kwargs)


class FiscalReceipt(models.Model):
    """Фискальный документ ФПО: продажа, возврат, внесение/изъятие наличных и
    Z-отчёт (закрытие смены). Единый журнал фискальных событий — все уходят
    оператору ФПО и в ГНС через одну очередь отправки. Это ОТДЕЛЬНАЯ неизменяемая
    запись (снимок позиций в items), а не ссылка на меняющийся заказ. Поля
    оператора (fiscal_sign/qr/operator_doc_id) заполняются, когда оператор принял
    документ; до подключения реального оператора их ставит заглушка.

    X-отчёт сюда НЕ пишется: он «без гашения», не фискальный и считается на лету.
    """
    KIND_CHOICES = [
        ('sale', 'Приход (продажа)'),
        ('return', 'Возврат прихода'),
        ('cash_in', 'Внесение наличных'),
        ('cash_out', 'Изъятие наличных'),
        ('z_report', 'Z-отчёт (закрытие смены)'),
    ]
    STATUS_CHOICES = [
        ('pending', 'В очереди на отправку'),
        ('offline', 'Офлайн-очередь (нет связи)'),
        ('sent', 'Принят ГНС'),
        ('failed', 'Ошибка отправки'),
    ]
    PAYMENT_CHOICES = [('cash', 'Наличные'), ('card', 'Карта')]

    id = models.AutoField(primary_key=True)
    order = models.ForeignKey(
        Order, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='fiscal_receipts', verbose_name="Заказ"
    )
    parent = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='returns', verbose_name="Чек продажи (для возврата)"
    )
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default='sale', verbose_name="Тип")
    payment_method = models.CharField(max_length=10, choices=PAYMENT_CHOICES, default='cash', verbose_name="Оплата")
    created_at = models.DateTimeField(default=get_true_now_utc, verbose_name="Время чека")
    cashier = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.SET_NULL, verbose_name="Кассир")
    shift = models.ForeignKey(
        Shift, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='fiscal_receipts', verbose_name="Смена"
    )

    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Налоги (суммы включены в total). Ставки берутся из настроек на момент чека.
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="НДС, %")
    vat_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="НДС, сом")
    sales_tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="НсП, %")
    sales_tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="НсП, сом")

    items = models.JSONField(default=list, blank=True, verbose_name="Позиции (снимок)")
    reason = models.CharField(max_length=255, blank=True, default="", verbose_name="Причина возврата")

    # Поля, которые заполняет оператор ФПО / ГНС при приёме чека.
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='pending', verbose_name="Статус")
    fiscal_sign = models.CharField(max_length=64, blank=True, default="", verbose_name="Фискальный признак (ФПД)")
    operator_doc_id = models.CharField(max_length=64, blank=True, default="", verbose_name="ID документа у оператора")
    qr = models.CharField(max_length=512, blank=True, default="", verbose_name="QR/ссылка чека")
    sent_at = models.DateTimeField(null=True, blank=True, verbose_name="Отправлен")
    error = models.CharField(max_length=512, blank=True, default="", verbose_name="Последняя ошибка")
    attempts = models.PositiveIntegerField(default=0, verbose_name="Попыток отправки")

    class Meta:
        db_table = "fiscal_receipts"
        verbose_name = "Фискальный чек"
        verbose_name_plural = "Фискальные чеки (ФПО)"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        label = "Возврат" if self.kind == "return" else "Чек"
        return f"{label} #{self.id} — {self.total} сом [{self.get_status_display()}]"

    @property
    def is_delivered(self) -> bool:
        return self.status == "sent"


class Setting(models.Model):
    """Простые настройки кассы (ключ-значение), которые владелец меняет в админке.
    Сейчас здесь хранится пароль доступа к отчётам (ключ 'report_password')."""
    key = models.CharField(max_length=50, unique=True, verbose_name="Ключ")
    value = models.CharField(max_length=255, blank=True, default="", verbose_name="Значение")

    class Meta:
        db_table = "settings"
        verbose_name = "Настройка"
        verbose_name_plural = "Настройки"

    def __str__(self):
        return f"{self.key} = {self.value}"


def get_setting(key, default=""):
    row = Setting.objects.filter(key=key).first()
    return row.value if row and row.value != "" else default


def set_setting(key, value):
    Setting.objects.update_or_create(key=key, defaults={"value": "" if value is None else str(value)})


# ─────────────────────────────────────────────────────────────────────────
# Реквизиты кассы для мастера первого запуска.
# Ключ -> (человекочитаемая подпись, значение по умолчанию).
# Эти же ключи подхватывает админка (orders/admin.py SETTING_LABELS).
# ─────────────────────────────────────────────────────────────────────────
SETUP_FIELDS = {
    # Бренд для печати на чеке (вывеска заведения)
    "brand_name":      ("Название бренда (печать на чеке)", "Bilal Fried Chicken"),
    # Организация
    "org_name":        ("Наименование организации", ""),
    "org_inn":         ("ИНН организации", ""),
    "tax_mode":        ("Режим налогообложения", ""),
    # Торговая точка
    "point_name":      ("Название точки", ""),
    "point_address":   ("Адрес точки", ""),
    # ККМ / касса
    "kkm_reg_number":  ("Регистрационный номер ККМ (РНМ)", ""),
    "kkm_serial":      ("Заводской номер ККМ", ""),
    "kassa_number":    ("Номер кассы", "1"),
    # Налоги
    "is_vat_payer":    ("Плательщик НДС", "0"),
    "vat_rate":        ("Ставка НДС, %", "12"),
    "sales_tax_rate":  ("Налог с продаж, %", "0"),
    # Принтеры
    "printer_cash":    ("Кассовый принтер", "XP-80"),
    "printer_kitchen": ("Кухонный принтер", "XP-80C (copy 1)"),
    # Связь с ГНС/ОФД (заполняется после регистрации ККМ)
    "ofd_url":         ("Адрес ОФД/ГНС (API)", ""),
    "ofd_key":         ("Ключ/токен ОФД", ""),
    # Служебное
    "setup_done":      ("Первичная настройка завершена", "0"),
}

# Поля, без которых мастер нельзя завершить.
SETUP_REQUIRED = ("brand_name", "org_name", "org_inn", "point_address")


def is_setup_done():
    """True, если первичная настройка кассы завершена."""
    try:
        return get_setting("setup_done", "0") == "1"
    except Exception:
        # Таблицы ещё нет (до миграций) — считаем, что не настроено, но
        # вызывающий код (middleware) сам не должен падать.
        return False


def get_config():
    """Все реквизиты кассы одним словарём (ключ -> значение с учётом дефолтов)."""
    return {k: get_setting(k, default) for k, (label, default) in SETUP_FIELDS.items()}
