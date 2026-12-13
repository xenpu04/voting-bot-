FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements-runtime.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements-runtime.txt

COPY . ./
RUN useradd --system --uid 10001 --create-home botuser \
    && mkdir -p /app/runtime_cache \
    && chown -R botuser:botuser /app

USER botuser
CMD ["python", "main.py"]
