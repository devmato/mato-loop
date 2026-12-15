FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim@sha256:e5b65587bce7de595f299855d7385fe7fca39b8a74baa261ba1b7147afa78e58

WORKDIR /app/apps/matoloop-relay
ENV UV_LINK_MODE=copy PYTHONPYCACHEPREFIX=/tmp/python-cache
COPY libs/python/relay /app/libs/python/relay
COPY apps/matoloop-relay ./
RUN uv sync --frozen --no-dev --no-editable && useradd --uid 10001 --create-home relay \
    && ln -s "$PWD/.venv/bin/matoloop-relay" /usr/local/bin/matoloop-relay \
    && mkdir /spool && chown relay:relay /spool
USER 10001:10001
RUN matoloop-relay --help >/dev/null
ARG MATOLOOP_VERSION
ENV MATOLOOP_VERSION=${MATOLOOP_VERSION}
EXPOSE 3978
CMD [".venv/bin/uvicorn", "matoloop_relay.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "3978", "--no-access-log"]
