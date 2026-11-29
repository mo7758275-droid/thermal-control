FROM python:3.12-slim
WORKDIR /app
COPY server.py .
COPY public/ public/
RUN useradd --create-home appuser
USER appuser
CMD ["python", "-u", "server.py"]
