from django.urls import path
from assessments import views

urlpatterns = [
    path("", views.assessment_list, name="assessment_list"),
    path("assessments/<int:assessment_id>/", views.assessment_detail, name="assessment_detail"),
    path("assessments/<int:assessment_id>/run/", views.trigger_assessment, name="trigger_assessment"),
    path("assessments/<int:assessment_id>/status/", views.assessment_status, name="assessment_status"),
    path("assessments/<int:assessment_id>/clarifying-questions.docx", views.export_clarifying_questions, name="export_clarifying_questions"),
    path("clarifying-questions/<int:cq_id>/answer/", views.answer_clarifying_question, name="answer_clarifying_question"),
]