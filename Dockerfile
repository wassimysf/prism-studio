# check=skip=SecretsUsedInArgOrEnv
FROM python:3.15-slim AS build
WORKDIR /build
COPY requirements.lock .
RUN python -m venv /venv \
 && /venv/bin/pip install --no-cache-dir --require-hashes --no-deps -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir "hatchling>=1.27" \
 && pip wheel --no-cache-dir --no-deps --no-build-isolation -w /wheel . \
 && /venv/bin/pip install --no-cache-dir --no-deps /wheel/*.whl \
 && /venv/bin/pip check \
 && rm -rf /venv/bin/pip* /venv/lib/python*/site-packages/pip /venv/lib/python*/site-packages/pip-*

FROM python:3.15-slim
LABEL org.opencontainers.image.title="PRISM Studio" \
      org.opencontainers.image.description="Audit claims against the records that are supposed to support them."
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin prism \
 && install -d -o prism -g prism /data
COPY --from=build /venv /venv
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PRISM_HOST=0.0.0.0 PRISM_PORT=8765 PRISM_DATA_DIR=/data \
    PRISM_ENVIRONMENT=production PRISM_AUTH_MODE=password PRISM_LOG_FORMAT=json
USER 10001
WORKDIR /data
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import os, urllib.request as r; r.urlopen(f'http://127.0.0.1:{os.environ[\"PRISM_PORT\"]}/readyz', timeout=4)"]
ENTRYPOINT ["prism-studio"]
CMD ["serve"]
