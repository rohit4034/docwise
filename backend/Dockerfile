FROM python:3.12-slim
# libGL/glib for cv2 (docTR pulls the GUI opencv-python wheel; without
# these `import cv2` fails in slim and OCR uploads die at runtime)
RUN apt-get update && apt-get install -y --no-install-recommends \
      libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
# CPU-only torch+torchvision first (small wheels, no CUDA), then the rest.
# PINNED MATCHED PAIR: torchvision is a binary extension built against one
# exact torch release. Unpinned, torch resolves to the newest CPU build
# (2.16.0+cpu) while python-doctr pulls torchvision from PyPI (0.29.2, built
# for torch 2.14) -> "operator torchvision::nms does not exist" at import.
# torchvision 0.29.0 declares torch==2.14.0 exactly, so install both from
# the PyTorch CPU index; requirements.txt repeats the pins so the second
# pip run cannot upgrade either one.
RUN pip install --no-cache-dir torch==2.14.0+cpu torchvision==0.29.0+cpu \
      --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r requirements.txt \
 && python -c "import cv2; from doctr.io import DocumentFile; from doctr.models import ocr_predictor; import pypdfium2; print('ocr imports ok, cv2', cv2.__version__)"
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
