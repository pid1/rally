FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src/ src/

RUN uv sync --no-dev --frozen

FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

WORKDIR /app
COPY --from=builder /app/.venv .venv
COPY --from=builder /app/src src/
COPY static/ static/
COPY templates/ templates/
COPY migrations/ migrations/
COPY entrypoint.sh entrypoint.sh

RUN chmod +x entrypoint.sh

# PYTHONPATH is not set in the base image, so appending to it left a trailing
# colon — and an empty path entry means the *current directory*, which put
# /app on sys.path on top of the /app/src we actually wanted. Nothing imports
# anything from /app (the migration runner finds its siblings through its own
# script directory), so this only ever widened the import surface. PATH is a
# different case and still appends: the base image does define it.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    RALLY_ENV=production \
    RALLY_DB_PATH="/data/rally.db"

EXPOSE 8000

# Do not run as root. The mount points are created and chowned *before*
# the VOLUME lines, because changes made to a declared volume path later
# in the build are discarded.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data /output \
    && chown -R 10001 /app /data /output

VOLUME /data
VOLUME /output

USER 10001

CMD ["./entrypoint.sh"]
