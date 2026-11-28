# crawlutron-rest

The HTTP service surface for crawlutron: the FastAPI application, the REST routes,
MCP tool handlers, and the CLI.

The service is a stateless execution surface. Callers own frontier queueing,
deduplication, persistence, and host-policy decisions; nothing here keeps caller
state.

```sh
crawl up --image crawlutron/crawlutron --tag 0.5.0 --yes
# health waits on http://127.0.0.1:8765/health (port 8765)
crawl <url>
```

Discovery: `GET /.well-known/crawler-service` and `GET /v1/capabilities`.

## License

MIT. See the repository's `LICENSE`.