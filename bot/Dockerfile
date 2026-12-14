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

# Railway mounts its persistent volume after the image is built. The mount
# hides the image directory and is initially root-owned, so the image's
# build-time chown alone is not enough.
COPY docker-entrypoint.py /usr/local/bin/zevix-entrypoint.py
RUN chmod 0755 /usr/local/bin/zevix-entrypoint.py

# The entrypoint starts as root only to repair volume ownership, then drops
# privileges to the unprivileged botuser before starting the application.
ENTRYPOINT ["python", "/usr/local/bin/zevix-entrypoint.py"]
CMD ["python", "main.py"]
