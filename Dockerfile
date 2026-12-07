# Hosted editor (Cloud Run). Runs `godshot web` with the 3D re-shoot guide (CPU torch).
# Runs, uploads and the model cache live on a GCS bucket mounted at /data (see scripts/deploy_web.sh).
FROM python:3.12-slim

# libegl1/libgles2: MediaPipe pose needs EGL even on CPU (without it the 3D guide falls back to blockout).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libegl1 libgles2 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-3d.txt ./
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements-3d.txt

ENV HF_HOME=/opt/hf
RUN python -c "from transformers import AutoImageProcessor, AutoModelForDepthEstimation as M; \
i='depth-anything/Depth-Anything-V2-Small-hf'; AutoImageProcessor.from_pretrained(i); M.from_pretrained(i)"

COPY . .
RUN pip install --no-cache-dir --no-deps -e .

ENV PYTHONUNBUFFERED=1 GODSHOT_CACHE_DIR=/data/cache GODSHOT_OUT_DIR=/data/out GODSHOT_UPLOAD_DIR=/data/uploads
CMD ["sh", "-c", "exec python -m godshot web --host 0.0.0.0 --port ${PORT:-8080}"]
