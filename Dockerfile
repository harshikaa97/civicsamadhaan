# syntax=docker/dockerfile:1
#
# Two stages:
#   builder  — installs the project (and therefore its dependencies) into a venv
#   runtime  — copies that venv and the source, drops root, runs uvicorn
#
# For pure-Python wheels the size win over a single stage is small. The stage
# split earns its keep in two ways: build tooling never reaches the final image,
# and the moment one dependency has no wheel and needs gcc, the compiler stays in
# the builder instead of shipping in production.

ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------- builder -----
FROM python:${PYTHON_VERSION}-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /build

RUN python -m venv "$VIRTUAL_ENV"

# Copy only what installing needs, so editing source does not invalidate the
# dependency layer — the slow step stays cached across rebuilds.
COPY pyproject.toml README.md ./
COPY app ./app

# Installs runtime dependencies AND the project itself, so `importlib.metadata`
# can report the real version inside the image (see app/main.py:_package_version).
RUN pip install .

# ---------------------------------------------------------------- runtime -----
FROM python:${PYTHON_VERSION}-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# Run as a non-root user: a container that is compromised should not be root.
# The uid/gid are fixed so bind-mount permissions are predictable.
RUN groupadd --system --gid 1001 app \
    && useradd --system --uid 1001 --gid app --create-home app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

# Source is copied alongside the venv so `import app` resolves to the working
# tree (cwd is first on sys.path). That is what makes `--reload` and the dev
# bind-mount in docker-compose behave the same way as a local `uvicorn`.
COPY --chown=app:app app ./app
COPY --chown=app:app alembic ./alembic
COPY --chown=app:app alembic.ini ./

USER app

EXPOSE 8000

# No --reload here: it is a development flag and docker-compose adds it.
# Multiple workers belong behind a process manager, not in this CMD.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
