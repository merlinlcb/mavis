# Mavis: one container with the web setup, speech, voice and (optionally) a
# small built-in CPU model. No model weights or voices are baked in; they are
# downloaded into /data from the setup pages when you choose them.

ARG OPENSET_IMAGE=ghcr.io/opensetlabs/openset-llm:v0.3.8

# The built-in model's engine (openset-llm, MIT). Only its binaries and
# scripts are copied; the model is fetched at setup time.
FROM ${OPENSET_IMAGE} AS openset

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    MAVIS_DATA=/data \
    OPENSET_LLM_HOME=/opt/openset-llm \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PATH=/opt/venv/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv ca-certificates tzdata curl libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    # openWakeWord pins tflite-runtime, which has no wheel for Python 3.12; Mavis uses its ONNX path only.
    && pip install --no-cache-dir --no-deps openwakeword==0.6.0
COPY --from=openset /opt/openset-llm /opt/openset-llm
RUN rm -rf /opt/openset-llm/models /opt/openset-llm/state
COPY mavis /app/mavis
WORKDIR /app
VOLUME /data
EXPOSE 8700
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fs http://127.0.0.1:8700/api/health || exit 1
CMD ["python3", "-m", "mavis"]
