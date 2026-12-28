FROM debian:sid-slim@sha256:07a3205e8583fdff12d2b05bd030f50437e9fd340ee616df0c05dc77af75767b AS python-base

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 python3-venv \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && useradd --uid 10001 --no-create-home app \
    && install -d -o app -g app /data

FROM python-base AS workspace-worker
COPY skill_worker.py /skill_worker.py
COPY superharry/skill_files.py /skill_files.py
USER app
ENTRYPOINT ["/usr/bin/python3", "-EsB", "/skill_worker.py"]

FROM python-base AS workspace-worker-host
RUN apt-get update \
    && apt-get install -y --no-install-recommends docker-cli \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY scripts/ scripts/
COPY skill_worker.py /skill_worker.py
COPY superharry/ /app/superharry/
ENTRYPOINT ["/usr/bin/python3", "-EsB", "-m", "scripts.workspace_worker"]

FROM python-base AS skill-worker
COPY requirements-skill.txt /requirements-skill.txt
RUN /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r /requirements-skill.txt
COPY skill_worker.py /skill_worker.py
COPY skill_network_client.py /skill_network_client.py
COPY superharry/skill_files.py /skill_files.py
COPY superharry/browser_tasks.py /browser_tasks.py
USER app
ENTRYPOINT ["/opt/venv/bin/python", "-EsB", "/skill_worker.py"]

FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS browser-node

FROM skill-worker AS skill-browser-worker
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers
COPY --from=browser-node /usr/local/bin/node /usr/local/bin/node
COPY --from=browser-node /usr/local/lib/node_modules/npm/ /usr/local/lib/node_modules/npm/
COPY superharry/skills/playwright/ /opt/playwright-skill/
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && cd /opt/playwright-skill/vendor \
    && npm ci --omit=dev \
    && npx playwright install --with-deps chromium \
    && chown -R app:app /opt/playwright-skill /opt/playwright-browsers \
    && chmod -R a+rX /opt/playwright-skill /opt/playwright-browsers
# The worker launches Node with PATH restricted to /usr/bin:/bin.
RUN ln -s /usr/local/bin/node /usr/bin/node
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers \
    SKILL_PLAYWRIGHT_ENTRYPOINT=/opt/playwright-skill/main.mjs \
    SKILL_PLAYWRIGHT_SESSION_ENTRYPOINT=/opt/playwright-skill/session.mjs
USER app
LABEL org.superharry.runtime="playwright-browser" \
      org.superharry.node="24.23.0" \
      org.superharry.npm="11.21.3" \
      org.superharry.upstream-playwright-skill="dd47a6a023e249eb1b36e9e943eab89d0900865d"
ENTRYPOINT ["/opt/venv/bin/python", "-EsB", "/skill_worker.py"]

FROM skill-worker AS skill-converter-worker
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-common=4:26.8.3.1-3 \
        libreoffice-core-nogui=4:26.8.3.1-3+b3 \
        libreoffice-writer-nogui=4:26.8.3.1-3+b3 \
        libreoffice-calc-nogui=4:26.8.3.1-3+b3 \
        libreoffice-impress-nogui=4:26.8.3.1-3+b3 \
    && rm -rf /var/lib/apt/lists/*
COPY superharry/skills/convert/main.py /opt/converter/main.py
COPY superharry/skills/convert/LIBREOFFICE-COPYRIGHT \
     superharry/skills/convert/MPL-2.0.txt \
     superharry/skills/convert/Apache-2.0.txt \
     superharry/skills/convert/PDF2DOCX-LICENSE.txt \
     superharry/skills/convert/PYMUPDF-LICENSE.txt \
     superharry/skills/convert/NOTICE.txt \
     /opt/converter/notices/
RUN chown -R root:root /opt/converter \
    && chmod 0444 /opt/converter/main.py \
    && chmod 0444 /opt/converter/notices/*
USER app
LABEL org.superharry.runtime="office-converter" \
      org.superharry.libreoffice="4:26.8.3.1-3+b3" \
      org.superharry.pdf2docx="0.5.8" \
      org.superharry.pymupdf="1.26.0"
ENTRYPOINT ["/opt/venv/bin/python", "-EsB", "/skill_worker.py"]

FROM python-base AS django
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=superharry.settings

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY superharry/ superharry/
COPY locale/ locale/
COPY SOUL.md SOUL.md
COPY scripts/ scripts/
COPY tests/ tests/
RUN DJANGO_SECRET_KEY=build-only python -m django compilemessages \
    && DJANGO_SECRET_KEY=build-only python -m django collectstatic --noinput

USER app
CMD ["sh", "-ec", "python -m django migrate --noinput && python -m django bootstrap_recovery && python -m django recover_chat_attempts && python -m django prepare_local_router && exec gunicorn --no-control-socket --workers 1 --threads 4 --bind 0.0.0.0:8000 superharry.wsgi:application"]

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS skill-ocr-worker
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=superharry.settings \
    HOME=/opt/paddleocr \
    PADDLEOCR_HOME=/opt/paddleocr \
    PADDLEX_HOME=/opt/paddleocr
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir paddleocr==3.3.2 paddlepaddle==3.1.1
WORKDIR /app
RUN python -m pip install --no-cache-dir Django==5.2.19 gunicorn==27.0.1 whitenoise==6.12.0 tzdata==2026.6 Pillow==13.0.0 PyYAML==6.0.2
COPY superharry/ ./superharry/
COPY scripts/provision_ocr_weights.py ./scripts/provision_ocr_weights.py
COPY scripts/ocr_docker_smoke.py ./scripts/ocr_docker_smoke.py
RUN PADDLEOCR_HOME=/opt/paddleocr python scripts/provision_ocr_weights.py
RUN useradd --uid 10001 --no-create-home app \
    && install -d -o app -g app /data \
    && chown -R app:app /opt/paddleocr
USER app
CMD ["sh", "-ec", "while :; do python -m django migrate --check >/dev/null 2>&1 && python -m django process_ocr || true; sleep 30; done"]
