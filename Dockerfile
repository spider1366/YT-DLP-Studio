FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    DEFAULT_SAVE_DIR=/data/downloads \
    APP_TEMP_DIR=/data/tmp \
    GTA6_SCRATCH_DIR=/data/work \
    GTA6_OUTPUT_DIR=/data/downloads/gta6_shorts

WORKDIR /app

# ffmpeg + ffprobe + DejaVu fonts are the only OS dependencies.
# --no-install-recommends avoids pulling every recommended extra.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY requirements.txt ./
# No build toolchain needed: every dependency is a pure-python wheel.
RUN python -m pip install --no-cache-dir --no-compile -r requirements.txt

COPY app.py ai_helper.py config.py start.sh Procfile runtime.txt ./
COPY docs ./docs
COPY static ./static

EXPOSE 8000

CMD ["sh", "./start.sh"]
