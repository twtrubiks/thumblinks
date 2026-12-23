FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY *.py ./
COPY static ./static

# 測試：docker build --target test .
FROM base AS test
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY tests ./tests
RUN python -m pytest -q -p no:cacheprovider

FROM base
RUN useradd --system --uid 10001 --user-group --no-create-home app && \
    mkdir /data && chown app:app /data
ENV THUMBLINKS_DATA=/data
USER app
VOLUME /data
EXPOSE 8790
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/', timeout=4)"]
CMD ["uvicorn", "app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8790", "--no-server-header"]
