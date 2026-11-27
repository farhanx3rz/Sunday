FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    SUNDAY_PROFILE=cloud \
    SUNDAY_ENV=production \
    SUNDAY_TASK_STORE=sql

WORKDIR /app

COPY backend /app/backend

RUN pip install --no-cache-dir \
    fastapi \
    "uvicorn[standard]" \
    "sqlalchemy[asyncio]" \
    asyncpg \
    psycopg2-binary \
    pgvector \
    aiosqlite \
    alembic \
    pydantic \
    pydantic-settings \
    PyJWT \
    cryptography \
    httpx \
    websockets \
    python-multipart \
    pypdf \
    reportlab \
    beautifulsoup4 \
    python-docx \
    openpyxl \
    python-pptx \
    Pillow

RUN useradd --create-home --shell /usr/sbin/nologin sunday && chown -R sunday:sunday /app
USER sunday

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request, sys; r = urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3); sys.exit(0 if r.status == 200 else 1)"

CMD ["sh", "-c", "python -m alembic -c backend/sunday/db/alembic/alembic.ini upgrade head && exec python -m uvicorn sunday.api.app:app --host 0.0.0.0 --port 8000 --proxy-headers"]
