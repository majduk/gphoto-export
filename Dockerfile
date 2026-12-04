FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Europe/Warsaw

RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/gphoto-export
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt -r requirements-dev.txt

COPY app ./app
COPY tests ./tests

VOLUME ["/config", "/data", "/photos"]
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/healthz', timeout=5)" || exit 1

CMD ["python", "-m", "app.main"]
