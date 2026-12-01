# Hygiene Bot as one image. Everything it remembers lives in one volume at /data.

FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so a change to the code does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE NOTICE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.14-slim
# An ordinary user: the bot needs no privileges, and holds a team's tokens.
RUN useradd --create-home --uid 10001 bot && mkdir /data && chown bot:bot /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    HYGIENEBOT_DATA_DIR=/data \
    HYGIENEBOT_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1
USER bot
VOLUME /data
EXPOSE 8321
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8321/healthz', timeout=3)"]
ENTRYPOINT ["hygienebot"]
# Until the bot has a long-running mode for real connections, the image runs the demo.
CMD ["demo", "--host", "0.0.0.0"]
