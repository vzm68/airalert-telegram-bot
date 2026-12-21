FROM python:3.13-slim

# ffmpeg: RTSP camera snapshots/clips; iputils-ping: power monitoring
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg iputils-ping \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Europe/Kyiv

WORKDIR /app
COPY pyproject.toml ./
COPY bot ./bot
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --create-home --uid 1000 bot && mkdir -p /app/data && chown bot:bot /app/data
USER bot

HEALTHCHECK --interval=60s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import time,sys; sys.exit(time.time()-int(open('data/heartbeat').read())>180)"

CMD ["python", "-m", "bot"]
