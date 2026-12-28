FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_THREAD_LIMIT=1 MINI_CLOUD=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates tesseract-ocr tesseract-ocr-eng gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 watcher
COPY requirements-cloud.txt ./
RUN python -m pip install --no-cache-dir -r requirements-cloud.txt && python -m pip check
COPY bot_watch.py inbox.py inbox_auth.py watch_ocr.py watch_store.py watch_sync.py cloud.py cloud_vault.py cloud_view.py ./
COPY cloud-entry.sh /usr/local/bin/mini
RUN chmod 755 /usr/local/bin/mini && gosu watcher python -c 'import cloud; print(cloud.check_engine())'
CMD ["mini"]
