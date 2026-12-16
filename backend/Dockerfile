FROM python:3.12-alpine

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.lock .
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" --timeout 120 --retries 5 -r requirements.lock

COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations

RUN addgroup -g 10001 payresolve \
    && adduser -D -u 10001 -G payresolve payresolve \
    && mkdir -p /app/data /app/data/runtime \
    && chown -R payresolve:payresolve /app

USER payresolve

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
