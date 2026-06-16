# syntax=docker/dockerfile:1
FROM python:3.12-slim

LABEL org.opencontainers.image.title="xppen-ack05-monitor"
LABEL org.opencontainers.image.description="Monitors XP-Pen ACK05 shortcut keyboard input via 2.4GHz USB receiver"
LABEL org.opencontainers.image.source="https://github.com/YOUR_USERNAME/xppen"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user for running the monitor
RUN useradd --create-home --shell /bin/bash ack05

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY scripts/ ./scripts/

# Run as non-root user
USER ack05

ENTRYPOINT ["bash", "/app/scripts/start.sh"]
