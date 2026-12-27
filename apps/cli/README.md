# crawlutron-cli — the command line for a running crawlutron service

The `crawlutron` command is the client for a running crawlutron service: one URL in, one crawl result out, for a terminal or a shell script.
It is not a crawler: it never fetches a page, validates a target, or reads robots.txt, because the service owns those decisions and the CLI only carries the answer back.

```sh
# A service must already be listening; `crawlutron up` below starts the container.
crawlutron https://example.com                    # one page, JSON to stdout
crawlutron https://example.com --deep-crawl bfs   # recursive crawl, depth 2 unless --max-depth is given
crawlutron up --image ghcr.io/adambarber/crawlutron --tag TAG  # start the service container, then crawl
crawlutron admit https://example.com               # dry-run admission verdict, no crawl
```

## Install

Python 3.12 and a running service. From a checkout of this repository,
`uv sync --extra dev` builds `.venv/` and installs every workspace member's console
script, `crawlutron` included, at `.venv/bin/crawlutron`. The client ships with the workspace
rather than as a separate install, so it always matches the service in the same tree.

## Start a service to crawl

`crawlutron up --tag 0.6.0` starts a published image, publishes it on the default base URL,
and waits for `/health`. `--tag` is required in docker mode and `latest` is refused, so a
deployment cannot silently roll forward. Passing `latest` prints one stderr line,
`refusing to auto-deploy 'latest'; pass an explicit --tag`, and exits `2`.
`crawlutron service up ...` reaches the same code path.

Docker must be on `PATH` for docker mode. Without Docker, `crawlutron up` starts the
service natively from the `crawlutron-service` entrypoint instead; `--no-docker` asks
for that door explicitly, and `--build`/`--pull` are docker operations that refuse
rather than being silently dropped. `--pull` pulls a missing image without asking,
`--no-wait-for-health` returns as soon as the service is started, and
`--health-timeout` bounds the wait (30 seconds by default).

## The service decides everything

Every flag becomes a field of one `POST /v1/crawl` body. The CLI sends nothing it was
not asked to send, so an omitted flag is a field the service fills from its own
defaults.

| You pass | The service receives |
| --- | --- |
| `--max-pages N`, `--max-depth N`, `--timeout N`, `--max-retries N` | `policy.limits.max_pages`, `max_depth`, `timeout_seconds`, `max_retries` |
| `--deep-crawl bfs` with no `--max-depth` | `policy.limits.max_depth: 2` |
| no `--deep-crawl` | `policy.limits.max_depth: 0` (one page) |
| `--strategy STRATEGY` (repeatable) | `policy.strategies` |
| `--robots` / `--no-robots` | `policy.limits.respect_robots`; unset leaves the service default |
| `-o json`, `jsonl`, `ndjson`, `markdown`, `csv` | `output_format` |

`--extraction` names one method from `CrawlExtractionMethod`, `--changed-since EPOCH`
and `--baseline-request-id ID` make the request a delta crawl, and `--trace` prints the
crawl trace after the result. `--trace` works on a blocking crawl or with `--wait`; with
`--async` or `--webhook` alone there is no result to trace, so it is refused with exit `2`.

## Asserting the server's policy file

`crawlutron crawl --policy PATH` loads a local TOML policy file through the same loader the
service uses and compares its SHA-256 with the `policy_file_sha256` the service advertises on
discovery before posting the crawl. A mismatch, an explicit-null server hash (synthetic
hostile-server parity; the live service omits the key when unloaded), an absent advertisement
(either a service predating this assertion or a service with no policy file loaded), or a
malformed hash refuses with exit `4` and no crawl request is sent; the refusal names both causes
and the remedy (`--policy`/`CRAWLUTRON_POLICY_FILE` on the service, or omit `--policy`). A locally
missing, malformed, stale-schema, out-of-range, unknown-key, YAML-named, blank, oversized,
invalid-UTF-8, or control-character path refuses with exit `2` before any network call. Invalid path text uses the shared `policy_file_path_refusal` reason in
service, environment and audit reporting; the CLI renders its usage line for `--policy`.
Surrounding whitespace is trimmed from `--policy` and `CRAWLUTRON_POLICY_FILE`. Without
`--policy` the CLI ignores `CRAWLUTRON_POLICY_FILE` and preserves its bytes. The flag is an
assertion only: it never merges the file into the request policy.

## Asking the service to admit a URL first

`crawlutron admit URL` sends the raw URL string to `POST /v1/admit` and prints the
service's verdict: `admitted`, `classification`, `canonical_url`, `checks`, and
`check_states`. The CLI validates nothing locally, so `ftp:` URLs and URLs carrying
userinfo reach the service and come back as its own verdicts. `--check-robots` opts in
to the one I/O arm (robots.txt); without it the robots check reports `not_run`.

| You pass | The service receives |
| --- | --- |
| `admit URL` | `{"url": "URL"}` |
| `admit URL --check-robots` | `{"url": "URL", "check_robots": true}` |

A refused verdict (`"admitted": false`) is an answer, not a failure: the verdict still
prints to stdout and exits `0`. A service 4xx exits `2`, an unreachable service exits `3`,
and a 200 body that is not an admit verdict exits `4`.

## Waiting for a crawl

A plain run blocks on one request (the client timeout is 300 seconds per request) and
prints the result when the service answers.

`--async` asks for a `202` acceptance and returns immediately, printing the acceptance
body. `--wait` asks for async and then polls the result endpoint every
`--poll-interval` seconds (1.0 by default, and it must be a finite positive number) until
the crawl reaches a terminal state; the poll loop has no overall time bound, so a long
crawl keeps polling. `--webhook URL` delivers the result to a URL instead, implies async,
and returns after the `202` unless `--wait` is also given; `--webhook` must be non-empty.

The base URL resolves as `--base-url`, then `CRAWLUTRON_BASE_URL`, then
`http://127.0.0.1:8765`; a base URL must be an `http` or `https` URL with a host. The key
resolves as `--key`, then `CRAWLUTRON_API_KEY`; with neither, the request is anonymous.

## Deployment audit

`crawlutron audit --json` reads the resolved configuration (environment plus
`CRAWLUTRON_POLICY_FILE` when set) and prints one JSON report: the operator roster, the
configured policy file's path and SHA-256 (or a structured refusal), the private-target
guard state, a masked settings projection, and per-knob plus structural check rows citing
the invariant tests they project; every knob in the derived operator roster has a row. It
checks configuration only, never live network posture, and the report is unsigned.

```sh
crawlutron audit --json                           # configuration-only report, exit 0 on PASS
```

The report exits `0` on a PASS verdict, `6` on a FAIL verdict such as
`CRAWLUTRON_ALLOW_PRIVATE_TARGETS=1`, and `2` for usage errors. A missing or malformed
policy file is reported as a structured refusal inside the JSON, never a traceback.

## Exit codes

The exit code is the machine-readable verdict. `crawlutron` with no arguments prints this
table to stderr and exits `2`.

| Code | Meaning |
| --- | --- |
| 0 | success, including an admit verdict (admitted or refused) printed to stdout |
| 1 | the service reported partial results (`--exit-on partial`, or `--exit-on any` with a failed result); `--exit-on` defaults to `none`, so this needs the flag |
| 2 | usage error, or a request the service rejected with a 4xx |
| 3 | the service refused the request, timed out, or could not be reached |
| 4 | protocol error: a 2xx body the CLI could not read as the contract says |
| 5 | stdout cannot carry the service's bytes (a text-only sink has no byte buffer) |
| 6 | `crawlutron audit --json` reported a FAIL verdict for the resolved configuration |
| 70 | an unexpected failure inside the CLI, reported in one line |
| 130 | interrupted (SIGINT) |

An internal crash never reports `1`. That code means the service reported partial
results, so a script can tell the two apart.

## Refusals and limits

- No crawl target is validated locally. A private target, a denied host, a robots refusal,
  or a bad field is the service's 4xx, echoed verbatim on stderr and reported as exit `2`.
  An unreachable service is exit `3`.
- One service body is capped at 16 MiB while it is buffered, so a hostile payload is
  refused as a protocol error (exit `4`) instead of held in memory.
- The report echo masks whole whitespace tokens and URL components carrying a secret-named
  pair candidate (before any top-level `=` or `:` run) or ambiguous encoded name. Named
  residuals stay verbatim: a path-only secret word without a pair shape and whitespace-split
  fragments beyond the adjacent value token are not rejoined.
- `crawlutron admit` forwards the URL verbatim and never refuses a scheme or userinfo
  locally; the service's verdict prints to stdout and exits `0`. A malformed 200 exits `4`.
- `crawlutron up` needs an explicit `--tag` and a docker binary on `PATH` in docker mode; without
  Docker it starts the service natively, or `--no-docker` asks for that door. It never
  defaults an image version and never deploys `latest`.

## Where to read next

- `docs/references/crawlutron-agent-contract.md`: the service contract the CLI speaks.
- `apps/service/README.md`: the process and container the client talks to.
- `README.md`: the service itself, its policy model, and its SSRF architecture.

## License

MIT. See the repository's `LICENSE`.
