from django.contrib import admin
from .models import (
    Vendor,
    Assessment,
    HECVATQuestion,
    EvidenceChunk,
    Verdict,
    InstitutionPolicy,
    InstitutionRequirement,
    Risk,
    ClarifyingQuestion
)

admin.site.register(Vendor)
admin.site.register(Assessment)
admin.site.register(HECVATQuestion)
admin.site.register(EvidenceChunk)
admin.site.register(Verdict)
admin.site.register(InstitutionPolicy)
admin.site.register(InstitutionRequirement)
admin.site.register(Risk)
admin.site.register(ClarifyingQuestion)