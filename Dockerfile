# syntax=docker/dockerfile:1.7

ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-alpine3.22 AS web-assets

ARG HLS_JS_VERSION=1.6.16
ARG HLS_JS_SHA256=d282339fed09a0987d55b49b41430a67d021861c24d33722e75e5ca2e5179c77

RUN HLS_JS_VERSION="${HLS_JS_VERSION}" HLS_JS_SHA256="${HLS_JS_SHA256}" python - <<'PY'
import hashlib
import io
import os
import tarfile
import urllib.request
from pathlib import Path

version = os.environ["HLS_JS_VERSION"]
expected = os.environ["HLS_JS_SHA256"]
url = f"https://registry.npmjs.org/hls.js/-/hls.js-{version}.tgz"
with urllib.request.urlopen(url, timeout=30) as response:
    package = response.read()
actual = hashlib.sha256(package).hexdigest()
if actual != expected:
    raise SystemExit(f"hls.js checksum mismatch: expected {expected}, got {actual}")

with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as archive:
    files = {
        "package/dist/hls.min.js": Path("/assets/static/hls.min.js"),
        "package/LICENSE": Path("/assets/licenses/hls.js/LICENSE"),
    }
    for member_name, destination in files.items():
        source = archive.extractfile(member_name)
        if source is None:
            raise SystemExit(f"missing {member_name} in hls.js package")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read())
PY

FROM python:${PYTHON_VERSION}-slim-bookworm AS edge-ocr

ARG APP_UID=10001
ARG APP_GID=10001

LABEL org.opencontainers.image.title="video-simulator" \
      org.opencontainers.image.description="Archived fishing-vessel video to live HLS simulator with OCR" \
      org.opencontainers.image.version="1.0" \
      org.opencontainers.image.variant="edge-ocr"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "${APP_GID}" simulator \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" \
        --no-create-home --shell /usr/sbin/nologin simulator

WORKDIR /app

COPY requirements-ocr.txt /tmp/requirements-ocr.txt
RUN python -m pip install -r /tmp/requirements-ocr.txt \
    && python -c "import cv2, numpy, onnxruntime, rapidocr_onnxruntime" \
    && rm -f /tmp/requirements-ocr.txt

ENV HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache

COPY --from=web-assets /assets/static /app/static
COPY --from=web-assets /assets/licenses /usr/share/licenses
COPY --chown=simulator:simulator simulator.py /app/simulator.py

USER simulator:simulator

EXPOSE 8081
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/status.json', timeout=2).read()"]

ENTRYPOINT ["python", "/app/simulator.py"]
CMD ["--host", "0.0.0.0", "--port", "8081"]

FROM python:${PYTHON_VERSION}-alpine3.22 AS edge-core

ARG APP_UID=10001
ARG APP_GID=10001

LABEL org.opencontainers.image.title="video-simulator" \
      org.opencontainers.image.description="Archived fishing-vessel video to live HLS simulator" \
      org.opencontainers.image.version="1.0" \
      org.opencontainers.image.variant="edge-core"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2

RUN apk add --no-cache ca-certificates ffmpeg font-dejavu \
    && addgroup -S -g "${APP_GID}" simulator \
    && adduser -S -D -H -u "${APP_UID}" -G simulator simulator

ENV HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache

WORKDIR /app

COPY --from=web-assets /assets/static /app/static
COPY --from=web-assets /assets/licenses /usr/share/licenses
COPY --chown=simulator:simulator simulator.py /app/simulator.py

USER simulator:simulator

EXPOSE 8081
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/status.json', timeout=2).read()"]

ENTRYPOINT ["python", "/app/simulator.py"]
CMD ["--host", "0.0.0.0", "--port", "8081"]
