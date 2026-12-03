# crawlutron-sdk

The Python client for a crawlutron service: async and sync clients, typed models,
and error mapping.

The SDK is deliberately a thin, curated client. It mirrors the served OpenAPI
schema by hand rather than importing `crawlutron`, so it stays installable beside
any application and carries no crawler dependency.

```python
from crawlutron_sdk import CrawlRequest, CrawlutronClient

async with CrawlutronClient(base_url="https://crawl.example.com", api_key="...") as client:
    capabilities = await client.capabilities()
    accepted = await client.crawl_async(CrawlRequest(url="https://example.com/"))
    result = await client.wait_for(accepted.request_id)
```

`CrawlutronClientSync` takes the same keyword arguments (`base_url=`, `api_key=`)
for synchronous use.

## License

MIT. See the repository's `LICENSE`.