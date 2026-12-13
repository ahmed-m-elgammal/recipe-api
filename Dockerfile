FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY lexicons ./lexicons
COPY scoring ./scoring
COPY scripts ./scripts

RUN pip install --no-cache-dir . && \
    mkdir -p data/index data/raw/fdc

# The index is built outside the image (470 MB download) and mounted:
#   docker compose up  (mounts ./data:/app/data)
ENV NUTRIMAP_HOST=0.0.0.0 \
    NUTRIMAP_PORT=8000

EXPOSE 8000
CMD ["python", "-m", "nutrimap.api.app"]
