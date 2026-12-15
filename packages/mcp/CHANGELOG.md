# Changelog

## [0.8.0](https://github.com/adambarber/crawlutron/compare/crawlutron-mcp-sdk-v0.7.0...crawlutron-mcp-sdk-v0.8.0) (2026-12-15)


### Features

* **extract:** a request's css/xpath selection reaches the extractor, and the inert dom method is retired ([#2220](https://github.com/adambarber/crawlutron/issues/2220)) ([#2249](https://github.com/adambarber/crawlutron/issues/2249)) ([7b23b27](https://github.com/adambarber/crawlutron/commit/7b23b273b7e209134839967a758777ba0ae02d34))
* **mcp:** the initialize/ping handshake, optional tool arguments, and no invented error codes ([#2238](https://github.com/adambarber/crawlutron/issues/2238)) ([#2262](https://github.com/adambarber/crawlutron/issues/2262)) ([96de85c](https://github.com/adambarber/crawlutron/commit/96de85c34903c26cfc40daf30ed6b7881640286b))


### Bug Fixes

* **emission:** one dump_json door, allow_nan always refused ([de22a87](https://github.com/adambarber/crawlutron/commit/de22a8709c39cf5d846b6c2d839af76c082621d1))
* **emission:** one dump_json door, allow_nan always refused ([#2143](https://github.com/adambarber/crawlutron/issues/2143)) ([#2165](https://github.com/adambarber/crawlutron/issues/2165)) ([de22a87](https://github.com/adambarber/crawlutron/commit/de22a8709c39cf5d846b6c2d839af76c082621d1))
* **robots,errors:** RFC 9309 group semantics, and an error wire that redacts keys ([#2094](https://github.com/adambarber/crawlutron/issues/2094), [#1962](https://github.com/adambarber/crawlutron/issues/1962)) ([0cfaecd](https://github.com/adambarber/crawlutron/commit/0cfaecdc8d5f352b0c1558eb7f2906d73c129024))
* **service,mcp:** oldest-issue batch - credential masking, suggestions pacing pin, bounded queue wait, MCP echo bounds ([#747](https://github.com/adambarber/crawlutron/issues/747) [#755](https://github.com/adambarber/crawlutron/issues/755) [#761](https://github.com/adambarber/crawlutron/issues/761) [#749](https://github.com/adambarber/crawlutron/issues/749)) ([#2120](https://github.com/adambarber/crawlutron/issues/2120)) ([bf31caf](https://github.com/adambarber/crawlutron/commit/bf31caf8b3a6d80e29b46e8a51d555c8035948e5))

## [0.7.0](https://github.com/adambarber/crawlutron/compare/crawlutron-mcp-sdk-v0.6.0...crawlutron-mcp-sdk-v0.7.0) (2026-12-07)


### Features

* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([#1381](https://github.com/adambarber/crawlutron/issues/1381)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **mcp:** the app relays the whole tool matrix over POST /mcp ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([9a4d208](https://github.com/adambarber/crawlutron/commit/9a4d208a1a63e144df27e7e4f52865ad7a0fb97a))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))
* **scope:** replace scope_regex with a typed NormalizedUrl scope ([#1677](https://github.com/adambarber/crawlutron/issues/1677)) ([019b088](https://github.com/adambarber/crawlutron/commit/019b088e55c200f95c369b9f0e0c152041d97a22))


### Bug Fixes

* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([#1552](https://github.com/adambarber/crawlutron/issues/1552)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* **ceiling:** make sync/MCP crawl timeout policy-derived and honest, refuse typed 504 on timeout ([#1154](https://github.com/adambarber/crawlutron/issues/1154)) ([b13d6dd](https://github.com/adambarber/crawlutron/commit/b13d6ddba954187d78ffc1d8063cb795da8b1473))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* **logging:** redact formatted exception text at the JSON sink ([#1820](https://github.com/adambarber/crawlutron/issues/1820)) ([#1824](https://github.com/adambarber/crawlutron/issues/1824)) ([3e8bbe5](https://github.com/adambarber/crawlutron/commit/3e8bbe5e71938b68b2af2bb7903676c5e9d8df41))
* **mcp:** emit id:null on JSON-RPC error responses ([#1357](https://github.com/adambarber/crawlutron/issues/1357)) ([040fa7e](https://github.com/adambarber/crawlutron/commit/040fa7ec411e070a1fa168cc2c127650103eb635))
* **mcp:** emit id:null on JSON-RPC error responses ([#1357](https://github.com/adambarber/crawlutron/issues/1357)) ([#1359](https://github.com/adambarber/crawlutron/issues/1359)) ([040fa7e](https://github.com/adambarber/crawlutron/commit/040fa7ec411e070a1fa168cc2c127650103eb635))
* **mcp:** escape attacker fields in request-failure logs ([#1417](https://github.com/adambarber/crawlutron/issues/1417)) ([71b74f7](https://github.com/adambarber/crawlutron/commit/71b74f7f93e117011ee48f97efaf61d4ac3d3d5e))
* **mcp:** escape attacker fields in the request-failure log ([#1417](https://github.com/adambarber/crawlutron/issues/1417)) ([#1418](https://github.com/adambarber/crawlutron/issues/1418)) ([71b74f7](https://github.com/adambarber/crawlutron/commit/71b74f7f93e117011ee48f97efaf61d4ac3d3d5e))
* **mcp:** hold caller concurrency slot across MCP effect run ([#1153](https://github.com/adambarber/crawlutron/issues/1153)) ([4fe6698](https://github.com/adambarber/crawlutron/commit/4fe66982fd838e5b225d06fb77dcb3ac894ac2e6))
* **mcp:** redact URLs in generic catch log instead of raw exception ([#1386](https://github.com/adambarber/crawlutron/issues/1386)) ([2617c00](https://github.com/adambarber/crawlutron/commit/2617c00805d7e8a8f39e6c067d02c880eec0e779))
* **mcp:** redact URLs in generic catch log instead of raw exception ([#1386](https://github.com/adambarber/crawlutron/issues/1386)) ([#1391](https://github.com/adambarber/crawlutron/issues/1391)) ([2617c00](https://github.com/adambarber/crawlutron/commit/2617c00805d7e8a8f39e6c067d02c880eec0e779))
* **mcp:** route ValueError tool errors through the redacted renderer ([#1387](https://github.com/adambarber/crawlutron/issues/1387)) ([dcb15a5](https://github.com/adambarber/crawlutron/commit/dcb15a5e017bd6a28e022fc5cd76785127202a06))
* **mcp:** route ValueError tool errors through the redacted renderer ([#1387](https://github.com/adambarber/crawlutron/issues/1387)) ([#1426](https://github.com/adambarber/crawlutron/issues/1426)) ([dcb15a5](https://github.com/adambarber/crawlutron/commit/dcb15a5e017bd6a28e022fc5cd76785127202a06))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([7933f90](https://github.com/adambarber/crawlutron/commit/7933f907f9e6142049bc56a954092befe9266134))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([4aa8103](https://github.com/adambarber/crawlutron/commit/4aa8103db7f4bc78d2b43ab3656f8d6add2cb10f))


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.6.0](https://github.com/adambarber/crawlutron/compare/crawlutron-mcp-v0.5.0...crawlutron-mcp-v0.6.0) (2026-12-06)


### Features

* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([#1381](https://github.com/adambarber/crawlutron/issues/1381)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **mcp:** the app relays the whole tool matrix over POST /mcp ([#1543](https://github.com/adambarber/crawlutron/issues/1543)) ([9a4d208](https://github.com/adambarber/crawlutron/commit/9a4d208a1a63e144df27e7e4f52865ad7a0fb97a))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))
* **scope:** replace scope_regex with a typed NormalizedUrl scope ([#1677](https://github.com/adambarber/crawlutron/issues/1677)) ([019b088](https://github.com/adambarber/crawlutron/commit/019b088e55c200f95c369b9f0e0c152041d97a22))


### Bug Fixes

* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([#1552](https://github.com/adambarber/crawlutron/issues/1552)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* **ceiling:** make sync/MCP crawl timeout policy-derived and honest, refuse typed 504 on timeout ([#1154](https://github.com/adambarber/crawlutron/issues/1154)) ([b13d6dd](https://github.com/adambarber/crawlutron/commit/b13d6ddba954187d78ffc1d8063cb795da8b1473))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* **logging:** redact formatted exception text at the JSON sink ([#1820](https://github.com/adambarber/crawlutron/issues/1820)) ([#1824](https://github.com/adambarber/crawlutron/issues/1824)) ([3e8bbe5](https://github.com/adambarber/crawlutron/commit/3e8bbe5e71938b68b2af2bb7903676c5e9d8df41))
* **mcp:** emit id:null on JSON-RPC error responses ([#1357](https://github.com/adambarber/crawlutron/issues/1357)) ([040fa7e](https://github.com/adambarber/crawlutron/commit/040fa7ec411e070a1fa168cc2c127650103eb635))
* **mcp:** emit id:null on JSON-RPC error responses ([#1357](https://github.com/adambarber/crawlutron/issues/1357)) ([#1359](https://github.com/adambarber/crawlutron/issues/1359)) ([040fa7e](https://github.com/adambarber/crawlutron/commit/040fa7ec411e070a1fa168cc2c127650103eb635))
* **mcp:** escape attacker fields in request-failure logs ([#1417](https://github.com/adambarber/crawlutron/issues/1417)) ([71b74f7](https://github.com/adambarber/crawlutron/commit/71b74f7f93e117011ee48f97efaf61d4ac3d3d5e))
* **mcp:** escape attacker fields in the request-failure log ([#1417](https://github.com/adambarber/crawlutron/issues/1417)) ([#1418](https://github.com/adambarber/crawlutron/issues/1418)) ([71b74f7](https://github.com/adambarber/crawlutron/commit/71b74f7f93e117011ee48f97efaf61d4ac3d3d5e))
* **mcp:** hold caller concurrency slot across MCP effect run ([#1153](https://github.com/adambarber/crawlutron/issues/1153)) ([4fe6698](https://github.com/adambarber/crawlutron/commit/4fe66982fd838e5b225d06fb77dcb3ac894ac2e6))
* **mcp:** redact URLs in generic catch log instead of raw exception ([#1386](https://github.com/adambarber/crawlutron/issues/1386)) ([2617c00](https://github.com/adambarber/crawlutron/commit/2617c00805d7e8a8f39e6c067d02c880eec0e779))
* **mcp:** redact URLs in generic catch log instead of raw exception ([#1386](https://github.com/adambarber/crawlutron/issues/1386)) ([#1391](https://github.com/adambarber/crawlutron/issues/1391)) ([2617c00](https://github.com/adambarber/crawlutron/commit/2617c00805d7e8a8f39e6c067d02c880eec0e779))
* **mcp:** route ValueError tool errors through the redacted renderer ([#1387](https://github.com/adambarber/crawlutron/issues/1387)) ([dcb15a5](https://github.com/adambarber/crawlutron/commit/dcb15a5e017bd6a28e022fc5cd76785127202a06))
* **mcp:** route ValueError tool errors through the redacted renderer ([#1387](https://github.com/adambarber/crawlutron/issues/1387)) ([#1426](https://github.com/adambarber/crawlutron/issues/1426)) ([dcb15a5](https://github.com/adambarber/crawlutron/commit/dcb15a5e017bd6a28e022fc5cd76785127202a06))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([7933f90](https://github.com/adambarber/crawlutron/commit/7933f907f9e6142049bc56a954092befe9266134))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([4aa8103](https://github.com/adambarber/crawlutron/commit/4aa8103db7f4bc78d2b43ab3656f8d6add2cb10f))
