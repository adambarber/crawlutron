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

## License

MIT. See the repository's `LICENSE`.
