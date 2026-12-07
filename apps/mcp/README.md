# crawlutron-mcp

The `crawlutron-mcp` server: a stdio MCP endpoint that is a thin HTTP client of a
running crawlutron service. The service is the single source of truth for
admission, policy, extraction, job state, and caller quota; this app relays
`tools/call` to it and never substitutes an in-process copy.

```sh
CRAWLUTRON_BASE_URL=http://127.0.0.1:8765 crawlutron-mcp   # serve MCP on stdio
crawlutron-mcp --base-url http://localhost:8765 --api-key KEY
```

The port is the service's own (`SERVICE_PORT`, `8765`); `apps/service/README.md` states the
same number, and `tests/invariants/test_readme_port_contract.py` holds every README to it.

`server/discover` and `tools/list` are answered from the shared
`crawlutron_mcp` library, so the tool contract is identical to the service's own
`POST /mcp`. Every other call is the service's own result object, relayed
untouched with no re-shaping.

If the service cannot be reached the app refuses at startup with a typed
`ServiceRefusal` naming the address and exits non-zero. There is no in-process
fallback and no offline mode: start the service first (`crawlutron up`), or point
`--base-url` at one that is already running.

## License

MIT. See the repository's `LICENSE`.
