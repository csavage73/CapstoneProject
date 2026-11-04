from django.contrib import admin

from .models import AnswerChoice, Exam, ExamSection, Passage, Question, Topic

admin.site.register(Exam)
admin.site.register(ExamSection)
admin.site.register(Topic)
admin.site.register(Passage)
admin.site.register(Question)
admin.site.register(AnswerChoice)
