FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATABASE_DIR=/data BACKUP_DIR=/data/backups CREATOR_OUTBOX_PATH=/data/creator_outbox.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 zevixbot && mkdir -p /data && chown -R zevixbot:zevixbot /app /data
USER zevixbot
CMD ["python", "main.py"]
