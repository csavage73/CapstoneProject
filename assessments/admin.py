from django.contrib import admin

from .models import QuestionResponse, TestAttempt

admin.site.register(TestAttempt)
admin.site.register(QuestionResponse)
