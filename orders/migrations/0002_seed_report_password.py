from django.db import migrations


def seed(apps, schema_editor):
    Setting = apps.get_model("orders", "Setting")
    # Создаём строку пароля отчётов, чтобы владелец сразу видел и менял её
    # в админке (раздел «Настройки»). Значение — исторический пароль по умолчанию.
    Setting.objects.get_or_create(key="report_password", defaults={"value": "28062006"})


def unseed(apps, schema_editor):
    Setting = apps.get_model("orders", "Setting")
    Setting.objects.filter(key="report_password").delete()


class Migration(migrations.Migration):
    dependencies = [("orders", "0001_initial")]
    operations = [migrations.RunPython(seed, unseed)]
