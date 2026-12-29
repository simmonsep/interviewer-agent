# Production image for the interview workbench.
# Stage 1 builds the web frontend; stage 2 installs the Python project and serves both.
# The same image runs the API, the migration job and every worker (the command differs).

FROM node:24-slim AS web
WORKDIR /src
RUN corepack enable
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./apps/web/
RUN cd apps/web && pnpm install --frozen-lockfile
COPY apps/web ./apps/web
RUN cd apps/web && pnpm build

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
# License files are part of the project metadata, so they must exist before install.
COPY pyproject.toml README.md LICENSE ./
COPY docs/third-party ./docs/third-party
COPY backend ./backend
COPY fixtures ./fixtures
COPY configs ./configs
RUN pip install .
COPY --from=web /src/apps/web/dist /app/web-dist
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser
EXPOSE 3100
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:3100/health',timeout=3).status==200 else 1)"]
# Override the command to run a migration or a worker; see docker-compose.prod.yml.
CMD ["python", "-m", "interview_agent.api", "--config", "/app/config/api.json", "--static-dir", "/app/web-dist", "--port", "3100"]
