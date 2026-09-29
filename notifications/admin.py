from django.contrib import admin

from .models import Notification, ReminderSetting

admin.site.register(ReminderSetting)
admin.site.register(Notification)
