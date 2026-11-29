
FROM python:3.12-slim

WORKDIR /app

COPY server.py .
COPY index.html styles.css dashboard.js camera.js ./public/

RUN useradd --create-home appuser

USER appuser

CMD ["python", "-u", "server.py"]
