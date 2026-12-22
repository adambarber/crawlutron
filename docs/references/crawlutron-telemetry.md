# Crawlutron Telemetry Posture

**Invariant:** the crawlutron service sends **zero** telemetry / usage analytics /
update phone-homes. This is a hard posture, not a preference: the service crawls
arbitrary public sites on a user's behalf and must not leak that activity — or a
stable device identifier — to third parties.

## The egress blackhole (un-bypassable chokepoint)

The deployment boundary is the guarantee. `docker-compose.yml` maps the Microsoft
analytics sinkhost family to `0.0.0.0` via the `crawlutron` service's `extra_hosts`:

- `mobile.events.data.microsoft.com`
- `browser.events.data.microsoft.com`
- `default.events.data.microsoft.com`
- `settings-win.data.microsoft.com`
- `dc.services.visualstudio.com`
- `rt.services.visualstudio.com`

`extra_hosts` writes `/etc/hosts`, which **every** resolver in the container
honours — glibc (`getaddrinfo`) for the Python fetchers and Chromium's system
resolver for browser navigations. A resolution to `0.0.0.0` fails the connect
before any bytes leave the process, so a library that ignores its own opt-out
flag still cannot reach its sink.

This chokepoint is placed at the deployment boundary, not at individual call
sites, so a new code path cannot route around it — consistent with the service's
general "harden the chokepoint, not the caller" rule.

The sinkhost set is therefore a *bounded, reviewed* list of Microsoft analytics
endpoints, not a general egress filter. Any new dependency that phones home gets
its sink host added here.

## What is intentionally NOT blocked

These are **legitimate crawl egress** and must stay open — do not add them to the
blackhole:

- Any public site being crawled (the whole point of the service).
- `api.github.com` / GitHub / CDN hosts that a page genuinely references as a
  resource.

## Verifying the posture (run after any rebuild)

Parse the compose manifest and confirm the sinkhole list, rather than counting
grep hits:

```sh
# The six sinkhosts must be present, each mapped to 0.0.0.0, in the crawlutron
# service's extra_hosts:
docker compose config \
  | python -c 'import sys, yaml
d = yaml.safe_load(sys.stdin)
hosts = d["services"]["crawlutron"]["extra_hosts"]
assert len(hosts) == 6, hosts
assert all(":0.0.0.0" in h for h in hosts), hosts
print("sinkhole chokepoint OK")'

# No per-component telemetry opt-out flag is asserted in the compose environment:
docker compose config \
  | python -c 'import sys, yaml
env = yaml.safe_load(sys.stdin)["services"]["crawlutron"]["environment"]
assert not any("telemetry" in str(v).lower() for item in env for v in item.values()), env
print("no per-component telemetry flag")'
```
