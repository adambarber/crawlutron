# crawlutron-api — the process that serves the crawl API

The `crawlutron-api` wheel builds one console script, `crawlutron-service`: one uvicorn
listener in front of the FastAPI app in `packages/rest`, with the worker, memory, and
browser-pool sizing that goes with it. Run it directly for development, or run the image
built from `apps/service/Dockerfile`, which is the same command with the same defaults.
It is not a crawling library and not a job scheduler: callers own queueing, dedupe, and
persistence, and `packages/rest` exposes the routes if what you want to embed is the app.

```bash
# Production: the same defaults the container uses.
crawlutron-service

# Development: hot reload and debug logging (reload pins one worker).
crawlutron-service --reload --log-level debug
```

## What a run looks like

It binds `127.0.0.1` on the service's one port and serves until interrupted. The first
thing to ask it is `GET /health` (liveness) and then `GET /ready` (it can accept work);
`GET /.well-known/crawler-service` and `GET /v1/capabilities` describe the contract the
client and MCP servers read.

In the image, the port is fixed at `8765`: compose, the image healthcheck, and the
ingress relay all name it, so changing it inside the container breaks them. `--port`
exists for local runs.

## Flags and the knobs behind them

| Flag | Default comes from | Effect |
| --- | --- | --- |
| `--host` | `CRAWLUTRON_HOST`, default `127.0.0.1` | Bind interface. |
| `--policy PATH` | `CRAWLUTRON_POLICY_FILE`, unset | TOML policy file; surrounding whitespace is trimmed and the flag is published to `CRAWLUTRON_POLICY_FILE` for forked workers (a blank flag leaves the environment/default unchanged). Invalid UTF-8, control-character, or unstatable paths share the typed `policy_file_path_refusal`; any refusal exits `2` before serving. |
| `--port` | `SERVICE_PORT`, `8765` | Listen port, local runs only. |
| `--workers N` | `CRAWLUTRON_WORKERS`, default `1` | Worker processes to serve. |
| `--log-level` | `CRAWLUTRON_LOG_LEVEL`, default `info` | Log level for uvicorn and the service; the flag is published to `CRAWLUTRON_LOG_LEVEL`. |
| `--log-config PATH` | the image's `/app/uvicorn-log-config.json` | JSON logging configuration; absent outside the image, so a plain checkout uses uvicorn's own. |
| `--reload` | off | Hot reload for development. |

The loaded policy file's SHA-256 is recorded at startup and advertised as `policy_file_sha256` on `/.well-known/crawler-service`, `/v1/capabilities`, and crawl response envelopes only when a policy file is loaded; the key is omitted otherwise so environment-only deployments keep their bytes. Startup records are emitted only after the JSON sink is configured, with paths redacted.

`--workers` is published back into `CRAWLUTRON_WORKERS` before any pool is sized. Each
forked worker re-imports the app and rebuilds its own settings, so the environment is the
only channel the fleet size crosses. A non-positive count is refused, never clamped:

```
crawlutron-service: --workers must be at least 1, not 0
```

and the process exits `2`. Under `--reload` the count is pinned to one (uvicorn cannot
reload a forked worker) and `--workers` is ignored.

## Workers divide one budget; they do not multiply it

Pool sizes are derived from the container's memory limit and CPU allowance, then divided
by the worker count. Two consequences that surprise people:

- Raising `--workers` does not raise browser concurrency. It splits the same fleet budget,
  so four workers get a quarter each. Scale with more containers instead.
- Browser pool size is derived from the container's memory limit and CPU allowance,
  then divided by the worker count; no environment variable overrides it.

## Refusals and limits

- A non-positive `--workers` exits `2` before uvicorn starts.
- Binding anywhere but loopback logs a warning at app startup: every anonymous caller on
  that network shares the default rate-limit bucket, and key issuance or revocation needs
  the operator token `CRAWLUTRON_KEY_ADMIN_TOKEN`. Bind `127.0.0.1`, or publish only to
  loopback the way `docker-compose.yml` does.
- With the private-target hatch on, a reachable bind refuses to start rather than serving
  an SSRF door that every anonymous caller inherits.
- The process owns no queue and no caller state. Restarting it drops in-flight work the
  caller has not accepted as its own.

## Where to read next

- `README.md`: the service's policy model, SSRF architecture, and environment surface.
- `docs/references/crawlutron-agent-contract.md`: the routes and payloads this process serves.
- `apps/cli/README.md`: the `crawlutron` client that talks to it.

## License

MIT. See the repository's `LICENSE`.
