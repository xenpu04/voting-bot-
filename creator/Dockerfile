FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ZEVIX_DATABASE_PATH=/srv/zevix/data/zevix.db

WORKDIR /srv/zevix

RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-runtime.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements-runtime.txt

COPY app ./app
RUN useradd --system --uid 10002 --create-home zevix \
    && mkdir -p /srv/zevix/data \
    && chown -R zevix:zevix /srv/zevix \
    && printf '%s\\n' \
       '#!/bin/sh' \
       'set -eu' \
       'mkdir -p /srv/zevix/data' \
       'chown -R zevix:zevix /srv/zevix/data' \
       'exec gosu zevix "$@"' \
       > /usr/local/bin/zevix-entrypoint \
    && chmod 0755 /usr/local/bin/zevix-entrypoint

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1

ENTRYPOINT ["/usr/local/bin/zevix-entrypoint"]
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
