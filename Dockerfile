FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY animax.py ./
COPY static ./static
ENV ANIMAX_HOST=0.0.0.0 ANIMAX_DATA_DIR=/data
VOLUME /data
EXPOSE 8790
CMD ["uv", "run", "--frozen", "--no-sync", "animax.py"]
