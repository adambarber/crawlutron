# crawlutron-service-app — owns the Dockerfile and the running container

`apps/service` is the deployable unit. It owns `Dockerfile` (the image definition,
built from the repository root context) and `crawlutron_service`, the runtime that
decides how the service runs. `packages/rest` stays the FastAPI library; this app
serves it.

```bash
# Production: the same defaults the container uses.
crawlutron-service

# Development: hot reload and debug logging (reload pins one worker).
crawlutron-service --reload --log-level debug
```

The runtime contract reads the operator knobs through `crawlutron.config.settings`:
`CRAWLUTRON_HOST` (default `127.0.0.1`), `CRAWLUTRON_WORKERS` (default `1`) and
`CRAWLUTRON_LOG_LEVEL` (default `info`). The port is fixed at `8765`, and the image
places its uvicorn log configuration at `/app/uvicorn-log-config.json`.
