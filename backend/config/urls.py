from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/', include('apps.users.urls')),
    path('api/products/', include('apps.products.urls')),
    path('api/orders/', include('apps.orders.urls')),
    path('api/pos/', include('apps.pos.urls')),
    path('api/payments/', include('apps.payments.urls')),
    path('api/transactions/', include('apps.transactions.urls')),
] 
