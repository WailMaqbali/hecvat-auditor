from django.urls import path
from assessments import views

urlpatterns = [
    path("", views.assessment_list, name="assessment_list"),
    path("assessments/new/", views.create_assessment, name="create_assessment"),
    path("assessments/<int:assessment_id>/", views.assessment_detail, name="assessment_detail"),
    path("assessments/<int:assessment_id>/run/", views.trigger_assessment, name="trigger_assessment"),
    path("assessments/<int:assessment_id>/status/", views.assessment_status, name="assessment_status"),
    path("assessments/<int:assessment_id>/upload/", views.upload_evidence, name="upload_evidence"),
    path("assessments/<int:assessment_id>/clarifying-questions.docx", views.export_clarifying_questions, name="export_clarifying_questions"),
    path("assessments/<int:assessment_id>/risk-assessment.docx", views.export_risk_assessment, name="export_risk_assessment"),
    path("assessments/<int:assessment_id>/risk-assessment.pptx", views.export_assessment_pptx, name="export_assessment_pptx"),
    path("clarifying-questions/<int:cq_id>/answer/", views.answer_clarifying_question, name="answer_clarifying_question"),
    path("policies/", views.policy_list, name="policy_list"),
    path("policies/upload/", views.upload_policy, name="upload_policy"),
    path("policies/<int:policy_id>/toggle/", views.toggle_policy, name="toggle_policy"),
]