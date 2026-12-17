# crawlutron-mcp — a stdio MCP server for a running crawlutron service

`crawlutron-mcp` speaks the Model Context Protocol on stdin/stdout, so an MCP client
(Claude Desktop, Cursor, or any client that launches stdio servers) can search, crawl,
render, map a site, or inspect a job through a running crawlutron service.
It is not a crawler and has no in-process fallback: every tool call is one HTTP request
to the service, and the server refuses to start when the service is missing,
unreachable, or speaking a different tool contract.

```bash
# 1. Start the service first (needs docker; TAG is a released image tag, never `latest`).
crawlutron up --tag TAG

# 2. Launch the server against it with uvx: bash uses the env, an MCP host uses flags.
CRAWLUTRON_BASE_URL=http://127.0.0.1:8765 uvx --from crawlutron-mcp crawlutron-mcp
uvx --from crawlutron-mcp crawlutron-mcp --base-url http://localhost:8765 --api-key KEY
```

`crawlutron mcp` runs the same stdio server from an installed CLI, with the same
`--base-url` and `--api-key` flags.

## Wire it into an MCP client

An MCP host launches the server itself, so the config is a command and an argument list,
not a shell line. This is the whole client-side setup for Claude Desktop or Cursor:

```json
{
  "mcpServers": {
    "crawlutron": {
      "command": "uvx",
      "args": ["--from", "crawlutron-mcp", "crawlutron-mcp", "--base-url", "http://127.0.0.1:8765"]
    }
  }
}
```

The `--from crawlutron-mcp` source names the published app package, so uvx fetches the
server directly without a separate install. Add `"--api-key", "KEY"` to `args` when the service issues keys; without it every call is
anonymous and shares the default rate-limit bucket.

## Startup proves the contract, or refuses

Before it serves a byte of MCP, the app checks three things and then refuses by name:

1. `GET /health` answers JSON. A captive portal or proxy interstitial returning `200`
   text is an unhealthy service, not a surprise on the first tool call.
2. The service advertises this app's protocol version (`2026-07-28`).
3. The service advertises all 18 tools this app can relay.

Any failure exits `3` with one stderr line, which is what an MCP host shows you when the
server will not start:

```
crawlutron-mcp: crawlutron service unreachable at http://127.0.0.1:8765: All connection attempts failed
```

It never starts in a degraded mode and never retries into a healthy-looking shell.

## What is answered locally, and what is relayed

| MCP request | Who answers |
| --- | --- |
| `initialize` | the app, built locally from the library's `initialize_result` |
| `ping` | the app, built locally from the library's `ping_response` |
| `notifications/initialized` | the app, silently: a notification gets no reply |
| `server/discover` | the app, from the compiled registry |
| `tools/list` | the app, from the compiled registry |
| `tools/call` | the service, at `POST /mcp`; the result object is relayed untouched |

Because the listing is local and the calls are remote, the two agree only when the
versions do. That is why startup compares the advertised roster instead of trusting it.

The 18 tools mirror REST doors one for one: `admit`, `search`, `crawl`,
`crawl_and_extract`, `render`, `map`, `policy_suggestions`, `create_job`, `get_job`,
`list_jobs`, `control_job`, `delete_job`, `read_crawl_result`, `read_crawl_trace`,
`register_watch`, `get_watch`, `list_watches`, `delete_watch`.

## Refusals and limits

- `async_mode`, `webhook_url`, and `output_format` are refused by the MCP crawl doors.
  Their own text says to use `POST /v1/crawl` for webhook or async delivery and for output
  formats. MCP callers get the blocking result instead.
- Watches created over MCP are poll-only: `webhook_url` is admitted through
  `POST /v1/watches` only.
- One `tools/call` is one HTTP request, so a long crawl keeps the client waiting for the
  whole crawl. The service's own deadline and policy govern how long that is.
- The service URL and key resolve exactly as the CLI's do: `--base-url`, then
  `CRAWLUTRON_BASE_URL`, then `http://127.0.0.1:8765`; `--api-key`, then
  `CRAWLUTRON_API_KEY`.

## Where to read next

- `apps/cli/README.md`: `crawlutron` and `crawlutron up`, the client this server assumes.
- `apps/service/README.md`: the process that answers `POST /mcp`.
- `docs/references/crawlutron-agent-contract.md`: the durable contract both apps share.

## License

MIT. See the repository's `LICENSE`.
