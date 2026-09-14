from django.urls import path
from assessments import views

urlpatterns = [
    path("assessments/<int:assessment_id>/run/", views.trigger_assessment, name="trigger_assessment"),
    path("assessments/<int:assessment_id>/status/", views.assessment_status, name="assessment_status"),
]