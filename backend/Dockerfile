FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt .
# CPU-only torch first (small wheel, no CUDA), then the rest.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements.txt
# Bake the embedding model into the image (~133 MB) so first request
# is not a download and the container works offline. Override the
# model with DOCWISE_EMBED_MODEL (then it downloads on first use).
ENV HF_HOME=/opt/hf-cache DOCWISE_MODEL_CACHE=/opt/hf-cache HF_HUB_DISABLE_XET=1
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5', device='cpu', cache_folder='/opt/hf-cache')"
COPY src ./src
COPY backend ./backend
COPY samples ./samples
ENV DOCWISE_DATA=/data/docwise.json
EXPOSE 8000
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000"]
