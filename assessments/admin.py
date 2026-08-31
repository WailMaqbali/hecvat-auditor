from django.contrib import admin
from .models import Vendor, Assessment, HECVATQuestion, EvidenceChunk, Verdict

admin.site.register(Vendor)
admin.site.register(Assessment)
admin.site.register(HECVATQuestion)
admin.site.register(EvidenceChunk)
admin.site.register(Verdict)