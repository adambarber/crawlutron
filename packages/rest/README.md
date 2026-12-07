# crawlutron-rest

The HTTP service surface for crawlutron: the FastAPI application, the REST routes,
and the MCP tool handlers.

The `crawlutron` command line lives in its own app member (`apps/cli`, the
`crawlutron-cli` wheel), which talks to this service over HTTP.

The service is a stateless execution surface. Callers own frontier queueing,
deduplication, persistence, and host-policy decisions; nothing here keeps caller
state.

Discovery: `GET /.well-known/crawler-service` and `GET /v1/capabilities`.

## License

MIT. See the repository's `LICENSE`.
