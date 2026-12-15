# Changelog

## [0.3.1](https://github.com/adambarber/crawlutron/compare/crawlutron-api-v0.3.0...crawlutron-api-v0.3.1) (2026-12-15)


### Bug Fixes

* **image:** one platform's browser in the image, and the size artifact proves it ([#2259](https://github.com/adambarber/crawlutron/issues/2259)) ([2183391](https://github.com/adambarber/crawlutron/commit/21833915f9e397e46372bb307448cbf550c0a7c3)), refs [#2226](https://github.com/adambarber/crawlutron/issues/2226)
* **release:** a container that renders, and artifacts that are signed ([910865e](https://github.com/adambarber/crawlutron/commit/910865ed928382cda6268eea07abedd7e853da5e))
* **transport,image:** a tunnel expiry ends quietly and every container's liveness probe answers ([#2252](https://github.com/adambarber/crawlutron/issues/2252)) ([74490af](https://github.com/adambarber/crawlutron/commit/74490af7661622753b4ec437562b42e56eb20d5b))


### Performance Improvements

* **ci:** cut the PR-to-merge critical path toward five minutes ([#1751](https://github.com/adambarber/crawlutron/issues/1751)) ([#2124](https://github.com/adambarber/crawlutron/issues/2124)) ([6ed3c67](https://github.com/adambarber/crawlutron/commit/6ed3c67d8cf56a4f3345637a37f0fdb06bc92b4e))


### Documentation

* NOTICE describes the shipped runtime, not the dev toolchain ([#1175](https://github.com/adambarber/crawlutron/issues/1175)) ([#2205](https://github.com/adambarber/crawlutron/issues/2205)) ([80f96b1](https://github.com/adambarber/crawlutron/commit/80f96b1d71592c8f73f42a718a757cdf4ec4aecb))

## [0.3.0](https://github.com/adambarber/crawlutron/compare/crawlutron-api-v0.2.0...crawlutron-api-v0.3.0) (2026-12-07)


### Features

* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))
* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([#1549](https://github.com/adambarber/crawlutron/issues/1549)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))


### Bug Fixes

* **apps:** size capacity from published workers, refuse a dead 202, mute notifications ([#1925](https://github.com/adambarber/crawlutron/issues/1925)) ([#1926](https://github.com/adambarber/crawlutron/issues/1926)) ([#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1985](https://github.com/adambarber/crawlutron/issues/1985)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **contracts:** fleet-size publish, CLI 202 refusal, MCP notification ([#1925](https://github.com/adambarber/crawlutron/issues/1925), [#1926](https://github.com/adambarber/crawlutron/issues/1926), [#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1984](https://github.com/adambarber/crawlutron/issues/1984)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* **service:** make the first run work outside the image ([#1755](https://github.com/adambarber/crawlutron/issues/1755)) ([2cea112](https://github.com/adambarber/crawlutron/commit/2cea11245cc0d67f6cdfe0b3838ce4cc34a87139))


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.2.0](https://github.com/adambarber/crawlutron/compare/crawlutron-service-app-v0.1.0...crawlutron-service-app-v0.2.0) (2026-12-06)


### Features

* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))
* **workspace:** declare and govern the apps/* workspace split, stage 1 ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([#1549](https://github.com/adambarber/crawlutron/issues/1549)) ([bb7558e](https://github.com/adambarber/crawlutron/commit/bb7558e6be102cb49194f91642d825e4ef24abf5))


### Bug Fixes

* **apps:** size capacity from published workers, refuse a dead 202, mute notifications ([#1925](https://github.com/adambarber/crawlutron/issues/1925)) ([#1926](https://github.com/adambarber/crawlutron/issues/1926)) ([#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1985](https://github.com/adambarber/crawlutron/issues/1985)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **contracts:** fleet-size publish, CLI 202 refusal, MCP notification ([#1925](https://github.com/adambarber/crawlutron/issues/1925), [#1926](https://github.com/adambarber/crawlutron/issues/1926), [#1927](https://github.com/adambarber/crawlutron/issues/1927)) ([#1984](https://github.com/adambarber/crawlutron/issues/1984)) ([add9989](https://github.com/adambarber/crawlutron/commit/add99893968236d90274c06b801e07a549f98999))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* **service:** make the first run work outside the image ([#1755](https://github.com/adambarber/crawlutron/issues/1755)) ([2cea112](https://github.com/adambarber/crawlutron/commit/2cea11245cc0d67f6cdfe0b3838ce4cc34a87139))
