from django.contrib import admin

from .models import ChatMessage, ChatSession, SupportMessage

admin.site.register(SupportMessage)
admin.site.register(ChatSession)
admin.site.register(ChatMessage)
