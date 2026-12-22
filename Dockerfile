FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY agent.py clinic_shared.py conversation_features.py db.py language_features.py receptionist_features.py web_server.py start.sh ./
COPY web ./web

RUN chmod +x /app/start.sh

# Pre-download Silero VAD / turn-detection model weights at build time.
RUN python agent.py download-files

EXPOSE 8080

CMD ["/app/start.sh"]
