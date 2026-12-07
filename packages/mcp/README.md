# crawlutron-mcp-sdk

MCP protocol and handler library for crawlutron’s Model Context Protocol
(MCP 2026-07-28) surface. The distribution is `crawlutron-mcp-sdk`; the import
name stays `crawlutron_mcp`.

This package provides protocol types, request validation, the tool registry,
and JSON-RPC request handling used by the crawlutron REST service's stateless
HTTP `POST /mcp` endpoint. It is consumed by `crawlutron-rest` as a library
(not a standalone stdio MCP server).

Bring the Docker service up with the shipped console script:

```sh
crawlutron-mcp-up --image crawlutron/crawlutron --tag 0.5.0 --yes
```

The service stays container-first; there is no local uvicorn/`serve` runtime
surface. Crawl authorization is handled by the REST service.

## License

MIT. See the repository's `LICENSE`.