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

# ffmpeg + ffprobe + DejaVu fonts (the ASS caption fallback) are the only OS deps.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["sh", "./start.sh"]
