from django.contrib import admin

from .models import ChatMessage, ChatSession, SupportMessage


@admin.register(SupportMessage)
class SupportMessageAdmin(admin.ModelAdmin):
    list_display = ("user", "subject", "message", "status", "created_at")
    list_filter = ("status", "subject")


admin.site.register(ChatSession)
admin.site.register(ChatMessage)
