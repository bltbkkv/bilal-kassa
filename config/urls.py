# config/urls.py
from django.contrib import admin
from django.urls import path, include, re_path
from django.conf import settings
from django.views.static import serve as media_serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('orders.urls')),
    # Фото блюд (медиа) отдаём всегда: на кассе DEBUG выключен, а встроенная
    # static()-раздача при DEBUG=False ничего не отдаёт; WhiteNoise обслуживает
    # только статику (CSS/JS), не медиа. Для локального киоска так безопасно.
    re_path(r'^media/(?P<path>.*)$', media_serve, {'document_root': settings.MEDIA_ROOT}),
]
