import os
import platform
import torch
import functools

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

# Force CPU for embeddings on Apple Silicon only — MPS runs out of memory
# on lower-RAM Macs for sentence-transformers. Does not affect Windows/CUDA
# machines, where this block is skipped entirely.
if platform.system() == "Darwin":
    @functools.wraps(torch.backends.mps.is_available)
    def _force_cpu():
        return False

    torch.backends.mps.is_available = _force_cpu

from celery import Celery

app = Celery("core")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()