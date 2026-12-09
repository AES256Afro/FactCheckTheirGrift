FROM python:3.12-slim

# ffmpeg pulls the audio track out of video posts for speech-to-text.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir '.[transcribe]'

RUN useradd --uid 10001 --create-home factcheck && mkdir /data && chown factcheck /data
USER factcheck

ENV DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8799 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/data/models
VOLUME ["/data"]
EXPOSE 8799

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8799\")}/health', timeout=4)"

ENTRYPOINT ["factcheck"]
CMD ["run"]
