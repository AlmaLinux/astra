# Stages: base -> build-base -> {resolve-deps, builder, dev}; base -> rds-ca; base -> runtime (the production image).
# The production image keeps no compilers, git, node or dev tools, and runs as an unprivileged user.

# Debian's nodejs package is older than the frontend tooling supports. Keep the major version in
# step with `node-version` in .github/workflows/deploy.yml.
FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS node

FROM python:3.15-slim@sha256:5983850b940f437e4bd323858be75fbdcca783d988d0101e4de0b7f4c56d74f5 AS base

# Runtime libraries only: tzdata-legacy, plus WeasyPrint (Pango/HarfBuzz plus the fonts used
# by the sponsorship invoice). psycopg2-binary and Pillow wheels bundle their own libraries.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata-legacy \
    libpango-1.0-0 \
    libpangoft2-1.0-0 \
    libharfbuzz-subset0 \
    fonts-montserrat \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# Dependencies live in a venv so the runtime stage can copy them without the toolchain.
ENV VIRTUAL_ENV=/opt/venv
ENV PATH=/opt/venv/bin:$PATH

FROM base AS build-base

# Toolchain for wheels that need compiling, the frontend build, and in-container JS execution tests.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libssl-dev \
    libpq-dev \
    libjpeg-dev \
    zlib1g-dev \
    git \
    && rm -rf /var/lib/apt/lists/* \
    && python -m venv /opt/venv

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

WORKDIR /app/astra_app

COPY requirements.txt requirements-dev.txt ./

# Resolution-only stage, built by `scripts/update-requirements-lock.sh`, which
# freezes it into requirements.lock. It shares `build-base` so versions are resolved
# against the same Python and system libraries the app image actually uses. The lock
# covers requirements-dev.txt too, so the dev tools are pinned like everything else.
FROM build-base AS resolve-deps
RUN pip install --no-cache-dir -r requirements.txt -r requirements-dev.txt

# Local development (docker-compose.yml): the source is bind-mounted over /app, so this
# stage only carries the toolchain and every dependency, dev tools included.
FROM build-base AS dev
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.txt -r requirements-dev.txt -c requirements.lock

# Keep entrypoint outside the bind-mounted /app volume (devcontainers/compose)
COPY docker/entrypoint.sh /usr/local/bin/astra-entrypoint
COPY docker/migrate.sh /usr/local/bin/migrate.sh
RUN chmod +x /usr/local/bin/astra-entrypoint /usr/local/bin/migrate.sh

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/astra-entrypoint"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--config", "/app/astra_app/gunicorn.conf.py"]

FROM build-base AS builder

# requirements.txt declares intent; requirements.lock pins every resolved
# version, transitive ones included, so a rebuild installs what was tested
# rather than whatever is newest on the day.
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.txt -c requirements.lock

# Lifecycle scripts stay off: no package in the lock needs them (esbuild gets its binary
# from the @esbuild/* optional dependency).
COPY frontend/package.json frontend/package-lock.json frontend/
RUN cd frontend && npm ci --ignore-scripts

COPY frontend frontend
RUN cd frontend && npm run build

COPY astra_app astra_app

# Collect static files for production.
# This intentionally runs at build time so the runtime container can serve
# `/static/` via WhiteNoise without requiring any writable volume.
RUN cd astra_app && python manage.py collectstatic --noinput

# Compile now: the runtime filesystem is read-only, so Python could not cache bytecode there.
RUN python -m compileall -q astra_app

# AWS's global RDS CA bundle, so the app can verify the database server (sslmode=verify-full; see
# DATABASE_SSLMODE in settings.py). AWS rotates CAs and republishes the file under the same URL, so
# the checksum is pinned: a changed bundle fails the build until someone has reviewed it and bumped
# RDS_CA_SHA256 (procedure in infra/README.md, "Database TLS").
FROM base AS rds-ca
ARG RDS_CA_URL=https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem
ARG RDS_CA_SHA256=90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b
RUN mkdir -m 0755 /etc/ssl/rds && python -c "import hashlib, sys, urllib.request; data = urllib.request.urlopen(sys.argv[1], timeout=60).read(); digest = hashlib.sha256(data).hexdigest(); assert digest == sys.argv[2], f'RDS CA bundle checksum {digest} does not match RDS_CA_SHA256'; open('/etc/ssl/rds/global-bundle.pem', 'wb').write(data)" "$RDS_CA_URL" "$RDS_CA_SHA256" && chmod 0644 /etc/ssl/rds/global-bundle.pem

FROM base AS runtime

ARG ASTRA_BUILD_SHA=""
ENV ASTRA_BUILD_SHA=$ASTRA_BUILD_SHA

# Fixed uid and gid so host bind mounts (rekor key, invoices: root:10001, 0640) can be given to it.
# No home directory: HOME points at /tmp, a tmpfs under `podman run --read-only`, for font and other caches.
RUN groupadd --system --gid 10001 astra \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin astra
ENV HOME=/tmp
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app/astra_app

COPY --from=builder /opt/venv /opt/venv
# Root-owned and read-only for the unprivileged `astra` user. No --chmod: it would also apply to
# the directory and strip the execute bit the user needs to reach the file.
COPY --from=rds-ca /etc/ssl/rds /etc/ssl/rds
COPY --from=builder /app/astra_app/astra_app astra_app
COPY --from=builder /app/astra_app/frontend/dist frontend/dist
# Served by core.views_static from BASE_DIR.parent/docs.
COPY docs/privacy-policy.md docs/privacy-policy.md
COPY gunicorn.conf.py .

COPY docker/entrypoint.sh /usr/local/bin/astra-entrypoint
COPY docker/migrate.sh /usr/local/bin/migrate.sh
RUN chmod +x /usr/local/bin/astra-entrypoint /usr/local/bin/migrate.sh

USER astra

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/astra-entrypoint"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--config", "/app/astra_app/gunicorn.conf.py"]
