from django.contrib import admin

from .models import PracticeScore, Recommendation, StudyLog

admin.site.register(StudyLog)
admin.site.register(Recommendation)
admin.site.register(PracticeScore)
