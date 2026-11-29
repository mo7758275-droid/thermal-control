FROM python:3.12-slim
WORKDIR /app
ENV OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir torch==2.7.1 --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir numpy==2.2.6 opencv-python-headless==4.12.0.88
COPY server.py gauge_model.py ./
COPY index.html styles.css dashboard.js camera.js vision.js analytics.js analytics.css ./public/
COPY weights_seed*.part* /tmp/weights/
RUN mkdir -p weights && for seed in 0 1 2; do cat /tmp/weights/weights_seed${seed}.part0 /tmp/weights/weights_seed${seed}.part1 > weights/weights_seed${seed}.pt; done && rm -rf /tmp/weights && useradd --create-home appuser
USER appuser
CMD ["python", "-u", "server.py"]
