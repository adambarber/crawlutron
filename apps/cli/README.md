# crawlutron-cli-app

The `crawl` command line for crawlutron: a thin HTTP client that forwards URL and
flags to a running service, which is the single source of truth for admission,
policy, and extraction.

```sh
crawl <url>                      # one page, JSON to stdout
crawl <url> --deep-crawl bfs     # recursive crawl
crawl up --image IMAGE --tag TAG # start the service container
```

The CLI performs no SSRF, policy, or URL validation of its own; it refuses what
the service refuses. The service must already be reachable (or started with
`crawl up`).

## Exit codes

`crawl` exits with one of these codes; `crawl` with no arguments prints the same
table to stderr and exits `2`.

| Code | Meaning |
| ---- | ------- |
| 0 | success |
| 1 | the service reported partial results (`--exit-on`) |
| 2 | usage error (bad flags, unparseable argv), or a request the service rejected (4xx) |
| 3 | the service refused the request or could not be reached |
| 4 | protocol error (a body the CLI could not read as the contract says) |
| 5 | stdout cannot carry the service's bytes (no byte buffer on a text-only sink) |
| 70 | an unexpected failure inside the CLI itself, reported in one line |
| 130 | interrupted (SIGINT) |

A crash never reports `1`: that code belongs to the service's partial-result
outcome, so an internal failure is always distinguishable from it.

## License

MIT. See the repository's `LICENSE`.
