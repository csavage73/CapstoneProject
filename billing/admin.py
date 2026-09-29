from django.contrib import admin

from .models import PaymentMethod, Plan, Subscription, Transaction

admin.site.register(Plan)
admin.site.register(Subscription)
admin.site.register(PaymentMethod)
admin.site.register(Transaction)
