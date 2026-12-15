# Changelog

## [0.4.0](https://github.com/adambarber/crawlutron/compare/crawlutron-cli-v0.3.0...crawlutron-cli-v0.4.0) (2026-12-15)


### Features

* **cli:** refuse unknown subcommands, no-Docker mode, typed Docker verdicts ([#2079](https://github.com/adambarber/crawlutron/issues/2079), [#2080](https://github.com/adambarber/crawlutron/issues/2080)) ([#2131](https://github.com/adambarber/crawlutron/issues/2131)) ([40be4e3](https://github.com/adambarber/crawlutron/commit/40be4e3bd2451a4c39f963f028ce7797f0659203))


### Bug Fixes

* **cli,core:** a 200 body is parsed once and a console line is masked in one pass ([#2144](https://github.com/adambarber/crawlutron/issues/2144), [#2130](https://github.com/adambarber/crawlutron/issues/2130)) ([#2242](https://github.com/adambarber/crawlutron/issues/2242)) ([2ad98fc](https://github.com/adambarber/crawlutron/commit/2ad98fc26db853b3dfc6e2d349b80635518953d1))
* **emission:** one dump_json door, allow_nan always refused ([de22a87](https://github.com/adambarber/crawlutron/commit/de22a8709c39cf5d846b6c2d839af76c082621d1))
* **emission:** one dump_json door, allow_nan always refused ([#2143](https://github.com/adambarber/crawlutron/issues/2143)) ([#2165](https://github.com/adambarber/crawlutron/issues/2165)) ([de22a87](https://github.com/adambarber/crawlutron/commit/de22a8709c39cf5d846b6c2d839af76c082621d1))

## [0.3.0](https://github.com/adambarber/crawlutron/compare/crawlutron-cli-v0.2.0...crawlutron-cli-v0.3.0) (2026-12-07)


### Features

* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))
* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([#1549](https://github.com/adambarber/crawlutron/issues/1549)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))


### Bug Fixes

* **apps:** size capacity from published workers, refuse a dead 202, mute notifications ([#1925](https://github.com/adambarber/crawlutron/issues/1925)) ([#1926](https://github.com/adambarber/crawlutron/issues/1926)) ([#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1985](https://github.com/adambarber/crawlutron/issues/1985)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **cli:** echo service bytes verbatim and decode only to pretty-print ([#1947](https://github.com/adambarber/crawlutron/issues/1947)) ([544acf7](https://github.com/adambarber/crawlutron/commit/544acf7ccf32b316db644328b584919d857e4f14))
* **cli:** echo service bytes verbatim and decode only to pretty-print ([#1947](https://github.com/adambarber/crawlutron/issues/1947)) ([#1950](https://github.com/adambarber/crawlutron/issues/1950)) ([544acf7](https://github.com/adambarber/crawlutron/commit/544acf7ccf32b316db644328b584919d857e4f14))
* **contracts:** fleet-size publish, CLI 202 refusal, MCP notification ([#1925](https://github.com/adambarber/crawlutron/issues/1925), [#1926](https://github.com/adambarber/crawlutron/issues/1926), [#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1984](https://github.com/adambarber/crawlutron/issues/1984)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.2.0](https://github.com/adambarber/crawlutron/compare/crawlutron-cli-app-v0.1.0...crawlutron-cli-app-v0.2.0) (2026-12-06)


### Features

* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))
* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([#1549](https://github.com/adambarber/crawlutron/issues/1549)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))


### Bug Fixes

* **apps:** size capacity from published workers, refuse a dead 202, mute notifications ([#1925](https://github.com/adambarber/crawlutron/issues/1925)) ([#1926](https://github.com/adambarber/crawlutron/issues/1926)) ([#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1985](https://github.com/adambarber/crawlutron/issues/1985)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **cli:** echo service bytes verbatim and decode only to pretty-print ([#1947](https://github.com/adambarber/crawlutron/issues/1947)) ([544acf7](https://github.com/adambarber/crawlutron/commit/544acf7ccf32b316db644328b584919d857e4f14))
* **cli:** echo service bytes verbatim and decode only to pretty-print ([#1947](https://github.com/adambarber/crawlutron/issues/1947)) ([#1950](https://github.com/adambarber/crawlutron/issues/1950)) ([544acf7](https://github.com/adambarber/crawlutron/commit/544acf7ccf32b316db644328b584919d857e4f14))
* **contracts:** fleet-size publish, CLI 202 refusal, MCP notification ([#1925](https://github.com/adambarber/crawlutron/issues/1925), [#1926](https://github.com/adambarber/crawlutron/issues/1926), [#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1984](https://github.com/adambarber/crawlutron/issues/1984)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
