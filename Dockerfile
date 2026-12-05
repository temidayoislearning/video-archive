FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY videoarchive ./videoarchive

ENV VA_DATA_DIR=/data \
    VA_LIBRARY_DIR=/library \
    VA_HOST=0.0.0.0 \
    VA_PORT=8000 \
    PYTHONUNBUFFERED=1

VOLUME ["/data", "/library"]
EXPOSE 8000
CMD ["python", "-m", "videoarchive", "serve"]
