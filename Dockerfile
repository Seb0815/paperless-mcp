FROM python:3.13-slim-bookworm@sha256:259123e71b6488a8f4e3fef8bbb35882348f8edbe7e824cdb70740c284a95183

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MCP_BIND=0.0.0.0
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py paperless.py ./

USER 10001:10001
EXPOSE 3001
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:3001/healthz', timeout=2).close()"]
CMD ["python", "server.py"]
