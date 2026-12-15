# Stash BooruTagger. Build the CPU image (default) or the NVIDIA GPU one:
#   docker build -t stash-boorutagger .
#   docker build -t stash-boorutagger:gpu --build-arg REQUIREMENTS=requirements-gpu.txt .
# See the README's "Docker" section, and docker-compose.yml.
FROM python:3.14-slim

# requirements.txt (CPU) or requirements-gpu.txt (NVIDIA, adds ~1.6 GB of CUDA libraries from pip).
ARG REQUIREMENTS=requirements.txt
# ffmpeg tags image clips that have no thumbnail in Stash (~250 MB). FFMPEG=false leaves it out.
ARG FFMPEG=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    HF_HOME=/models/.huggingface \
    BOORUTAGGER_CONFIG=/data/config.json \
    BOORUTAGGER_DB=/data/boorutagger.db \
    BOORUTAGGER_MODELS=/models

RUN if [ "$FFMPEG" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY requirements.txt requirements-gpu.txt ./
RUN pip install -r "$REQUIREMENTS"
COPY app ./app
COPY static ./static
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# /data holds the settings and database (back it up); /models the downloaded models (can be
# re-downloaded). The entrypoint runs the app as PUID:PGID (default 1000:1000), not as root.
RUN mkdir -p /data /models
VOLUME ["/data", "/models"]

# Inside the container the app must listen on all interfaces; who can reach it is decided by how
# the port is published (docker-compose.yml publishes it on 127.0.0.1 only).
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7860/', timeout=4)"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860"]
