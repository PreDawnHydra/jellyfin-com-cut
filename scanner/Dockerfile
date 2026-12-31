FROM python:3.13-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY comcut ./comcut
RUN pip install --no-cache-dir . && mkdir -p /data /recordings && chown 1000:1000 /data

ENV PYTHONUNBUFFERED=1
USER 1000:1000
VOLUME /data
EXPOSE 8099
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/api/status', timeout=8)"]
ENTRYPOINT ["comcut"]
CMD ["serve"]
