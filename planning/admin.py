from django.contrib import admin

from .models import Note, StudyPlan, StudyProfile, StudyTask

admin.site.register(StudyProfile)
admin.site.register(StudyPlan)
admin.site.register(StudyTask)
admin.site.register(Note)
