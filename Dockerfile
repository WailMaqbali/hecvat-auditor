FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
# CUDA build on the VM, CPU build for Mac testing (set TORCH_INDEX in .env)
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu126
COPY requirements.txt .
RUN grep -v '^torch' requirements.txt > req.txt \
 && pip install "torch==2.14.0" --index-url ${TORCH_INDEX} \
 && pip install -r req.txt
COPY . .
RUN python manage.py collectstatic --noinput