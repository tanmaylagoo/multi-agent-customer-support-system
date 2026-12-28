FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY requirements.txt .
# -m gives the user a home directory, which NeMo Guardrails and the model SDKs use for caches.
RUN pip install -r requirements.txt && useradd -r -m -u 10001 atlas
COPY app ./app
# Seed orders/policies (read by app/db.py at startup) and the NeMo Guardrails config.
COPY data ./data
COPY rails ./rails
USER atlas
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--proxy-headers"]
