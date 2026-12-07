# crawlutron-mcp — protocol, registry, and handlers for the MCP surface

The Model Context Protocol library behind crawlutron's MCP support: the protocol types,
the request validator, the 18-tool registry, and the JSON-RPC handler that answers them.
It is a library, not a server — the stdio server an MCP host launches is the
`crawlutron-mcp` app (`apps/mcp`), and the HTTP endpoint that executes tool calls is
`POST /mcp` in `crawlutron-rest`.

```python
from crawlutron_mcp import TOOL_SPECS, TOOLS_BY_NAME

print(len(TOOL_SPECS))  # 18
print(TOOLS_BY_NAME["crawl"])  # one spec per tool, keyed by name
```

## What it decides, and what it leaves to the caller

`handle_mcp_request(body, *, protocol_version_header, method_header, name_header, settings,
shutdown_event, ...) -> tuple[int, JsonValue | None]` is the door the REST app calls: it
takes the parsed JSON-RPC body and the three headers an MCP client sends, and returns the
HTTP status and JSON body. Everything that needs a process — the job store, the result
store, the watch store, the caller's credentials — arrives as an argument. The package
keeps no connection and no cache of its own, which is what lets the service stay
stateless.

`crawlutron_mcp.transport` declares `ServiceTransport` as a `Protocol`, so this wheel
ships no transport implementation. Adding a transport means implementing the port, not
patching the handler.

## The protocol it speaks

- Version `2026-07-28`, the only entry in `SUPPORTED_PROTOCOL_VERSIONS`; the version also
  travels in the MCP metadata key `io.modelcontextprotocol/protocolVersion`.
- JSON-RPC errors are the standard codes plus two MCP-specific ones:
  `-32600` invalid request, `-32601` method not found, `-32602` invalid params, `-32603`
  internal error, `-32020` header mismatch, `-32022` unsupported protocol version.

The 18 tools, verified from the registry:

`admit`, `search`, `crawl`, `crawl_and_extract`, `render`, `map`, `policy_suggestions`,
`create_job`, `get_job`, `list_jobs`, `control_job`, `delete_job`, `read_crawl_result`,
`read_crawl_trace`, `register_watch`, `get_watch`, `list_watches`, `delete_watch`.

## Refusals a caller must expect

- An unknown method is `-32601`, and malformed params are `-32602`; neither is retried.
- A client whose protocol version is not the supported one is refused with `-32022`. A
  request missing the `MCP-Protocol-Version`, `Mcp-Method`, or `Mcp-Name` header is
  `-32020` header mismatch — the handler never guesses the method from the body alone.
- An unknown tool is `-32602` with a `code` naming it, so a typo reads as a typo rather
  than as a method error.

## The one console script is Docker bring-up

`crawlutron-mcp-up` starts the service container and waits for `/health`:

```bash
crawlutron-mcp-up --image ghcr.io/adambarber/crawlutron --tag 0.6.0 --yes
```

`--tag` is required and `latest` is refused, so a bring-up never resolves to whatever was
published last. It exits non-zero, with a named reason, when `docker` is not on `PATH` or
when the image cannot be pulled or started. It does not run the MCP server — that is
`crawlutron-mcp` from the app member, which speaks stdio.

## Where it sits

- Imports `crawlutron-core` (the engine and the Docker lifecycle entry point) and
  `pydantic`.
- Imported by `crawlutron-rest`, which mounts this handler at `POST /mcp`, and by the
  `crawlutron-mcp` stdio app, which compiles its `tools/list` answer from the same
  registry. Nothing here imports either of them.

## Install

`crawlutron-mcp` is a workspace member wheel. Its `__all__` is the registry —
`TOOL_SPECS` and `TOOLS_BY_NAME` — so import those two to read the surface and
`crawlutron_mcp.server` for the handler.

## License

MIT. See the repository's `LICENSE`.
