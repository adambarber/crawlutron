# Changelog

## [0.7.0](https://github.com/adambarber/crawlutron/compare/crawlutron-rest-v0.6.1...crawlutron-rest-v0.7.0) (2026-12-15)


### Features

* **extract:** a request's css/xpath selection reaches the extractor, and the inert dom method is retired ([#2220](https://github.com/adambarber/crawlutron/issues/2220)) ([#2249](https://github.com/adambarber/crawlutron/issues/2249)) ([7b23b27](https://github.com/adambarber/crawlutron/commit/7b23b273b7e209134839967a758777ba0ae02d34))
* **mcp:** the initialize/ping handshake, optional tool arguments, and no invented error codes ([#2238](https://github.com/adambarber/crawlutron/issues/2238)) ([#2262](https://github.com/adambarber/crawlutron/issues/2262)) ([96de85c](https://github.com/adambarber/crawlutron/commit/96de85c34903c26cfc40daf30ed6b7881640286b))


### Bug Fixes

* **admission:** a measured loop lag reaches the kernel, and one gate carries the probe ([#1145](https://github.com/adambarber/crawlutron/issues/1145)) ([c6d7ae6](https://github.com/adambarber/crawlutron/commit/c6d7ae66db731e77a8a6b2ea641f3668507562e6))
* **admission:** robots chunk deadlines keep completed decisions ([#1161](https://github.com/adambarber/crawlutron/issues/1161)) ([#2209](https://github.com/adambarber/crawlutron/issues/2209)) ([6905dae](https://github.com/adambarber/crawlutron/commit/6905daecfa2b4aa9b97802b91f1a21f5b93c8a08))
* **crawl:** one-shot webhook delivery requires an authenticated caller ([#1151](https://github.com/adambarber/crawlutron/issues/1151)) ([7493f61](https://github.com/adambarber/crawlutron/commit/7493f61314428da75993a706ab175bf9e48fd87c))
* ownership survives failure paths - bound stores close or report, atomic writes close their fds ([#1135](https://github.com/adambarber/crawlutron/issues/1135),[#2087](https://github.com/adambarber/crawlutron/issues/2087)) ([#2204](https://github.com/adambarber/crawlutron/issues/2204)) ([ae8baf7](https://github.com/adambarber/crawlutron/commit/ae8baf7c82a4dac75dc4fe5a0a46251f91f45584))
* **rest:** a response perimeter carries the three static headers and no store on a secret ([#2217](https://github.com/adambarber/crawlutron/issues/2217)) ([#2247](https://github.com/adambarber/crawlutron/issues/2247)) ([1c624d3](https://github.com/adambarber/crawlutron/commit/1c624d3faa2135f9b68d9baa04408c2f664e9f62))
* **rest:** hand the terminating body message through the capped receive ([#2118](https://github.com/adambarber/crawlutron/issues/2118)) ([#2121](https://github.com/adambarber/crawlutron/issues/2121)) ([17db9ca](https://github.com/adambarber/crawlutron/commit/17db9caed4eb46845c328f1dffa92f62f78ae9d0))
* **rest:** one aggregate body budget per request beside the per-read idle window ([#2118](https://github.com/adambarber/crawlutron/issues/2118)) ([#2197](https://github.com/adambarber/crawlutron/issues/2197)) ([bb5f7bf](https://github.com/adambarber/crawlutron/commit/bb5f7bf08fa964ed61baefa230b47a5ee3426be5))
* **service,mcp:** oldest-issue batch - credential masking, suggestions pacing pin, bounded queue wait, MCP echo bounds ([#747](https://github.com/adambarber/crawlutron/issues/747) [#755](https://github.com/adambarber/crawlutron/issues/755) [#761](https://github.com/adambarber/crawlutron/issues/761) [#749](https://github.com/adambarber/crawlutron/issues/749)) ([#2120](https://github.com/adambarber/crawlutron/issues/2120)) ([bf31caf](https://github.com/adambarber/crawlutron/commit/bf31caf8b3a6d80e29b46e8a51d555c8035948e5))
* **service:** make the graceful-pause shutdown path reachable ([#1673](https://github.com/adambarber/crawlutron/issues/1673)) ([#2111](https://github.com/adambarber/crawlutron/issues/2111)) ([c034a8c](https://github.com/adambarber/crawlutron/commit/c034a8c16ddaa2aac12f8b4c66ffd858c6c2d2bc))
* **watches:** close the anonymous watch relay at delivery and refuse before admission ([#1151](https://github.com/adambarber/crawlutron/issues/1151)) ([b0c809d](https://github.com/adambarber/crawlutron/commit/b0c809d30da7675516ee74c423e8a5c5067d9c80))

## [0.6.1](https://github.com/adambarber/crawlutron/compare/crawlutron-rest-v0.6.0...crawlutron-rest-v0.6.1) (2026-12-07)


### Bug Fixes

* **rest:** classify every route guard by its refusal evidence ([#1857](https://github.com/adambarber/crawlutron/issues/1857)) ([#2085](https://github.com/adambarber/crawlutron/issues/2085)) ([8c44401](https://github.com/adambarber/crawlutron/commit/8c444010b0fbf5129a7d93cab2cb86721a3067e5))


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.6.0](https://github.com/adambarber/crawlutron/compare/crawlutron-rest-v0.5.0...crawlutron-rest-v0.6.0) (2026-12-06)


### Features

* **admit:** add process-scope TaskScope and migrate lifecycle callers ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([89e20e2](https://github.com/adambarber/crawlutron/commit/89e20e2504d49507070c330b4960ce8fdafad823))
* **admit:** add process-scope TaskScope and migrate lifecycle callers ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([89e20e2](https://github.com/adambarber/crawlutron/commit/89e20e2504d49507070c330b4960ce8fdafad823))
* **api:** stateless retry identity on spend-heavy POST doors ([#1152](https://github.com/adambarber/crawlutron/issues/1152)) ([3b885df](https://github.com/adambarber/crawlutron/commit/3b885dfa1722866e417137f8b19e5c084deadae3))
* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **errors:** one typed renderer across REST/MCP/CLI/SDK ([#1374](https://github.com/adambarber/crawlutron/issues/1374)) ([#1381](https://github.com/adambarber/crawlutron/issues/1381)) ([f2bb9dd](https://github.com/adambarber/crawlutron/commit/f2bb9dd16c23e3ff33e13f98522b6cfae0fdc195))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))
* **rest:** expose operator key rotation door ([#823](https://github.com/adambarber/crawlutron/issues/823)) ([ead7d34](https://github.com/adambarber/crawlutron/commit/ead7d34487f16996375f63e709d019c72fbd9319))
* **rest:** expose operator key rotation door ([#823](https://github.com/adambarber/crawlutron/issues/823)) ([#1393](https://github.com/adambarber/crawlutron/issues/1393)) ([ead7d34](https://github.com/adambarber/crawlutron/commit/ead7d34487f16996375f63e709d019c72fbd9319))
* **scope:** replace scope_regex with a typed NormalizedUrl scope ([#1677](https://github.com/adambarber/crawlutron/issues/1677)) ([019b088](https://github.com/adambarber/crawlutron/commit/019b088e55c200f95c369b9f0e0c152041d97a22))


### Bug Fixes

* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* admit search caller quota before the paid provider call ([#1532](https://github.com/adambarber/crawlutron/issues/1532)) ([#1552](https://github.com/adambarber/crawlutron/issues/1552)) ([78b01a9](https://github.com/adambarber/crawlutron/commit/78b01a90f8a7877ae614d77804894106b9f89090))
* an out-of-range retention window no longer deletes every terminal row ([#1752](https://github.com/adambarber/crawlutron/issues/1752)) ([54d7286](https://github.com/adambarber/crawlutron/commit/54d7286c580363357f96c27bee2ef49975f7ecd7))
* **api:** stateless retry identity on spend-heavy POST doors ([#1152](https://github.com/adambarber/crawlutron/issues/1152)) ([70a55b0](https://github.com/adambarber/crawlutron/commit/70a55b0ed509fa084e61e36d02cd804b15a4211a))
* **api:** stateless retry identity on spend-heavy POST doors ([#1152](https://github.com/adambarber/crawlutron/issues/1152)) ([70a55b0](https://github.com/adambarber/crawlutron/commit/70a55b0ed509fa084e61e36d02cd804b15a4211a))
* **auth:** bind the body proof to the verified hash and keep the pure admit arm answering ([#1783](https://github.com/adambarber/crawlutron/issues/1783)) ([#1806](https://github.com/adambarber/crawlutron/issues/1806)) ([bd362ad](https://github.com/adambarber/crawlutron/commit/bd362adb84268c003a3349c9df540741f9a1266c))
* **ceiling:** make sync/MCP crawl timeout policy-derived and honest, refuse typed 504 on timeout ([#1154](https://github.com/adambarber/crawlutron/issues/1154)) ([b13d6dd](https://github.com/adambarber/crawlutron/commit/b13d6ddba954187d78ffc1d8063cb795da8b1473))
* clear CodeQL auth and URL assertion alerts ([#1198](https://github.com/adambarber/crawlutron/issues/1198)) ([8771294](https://github.com/adambarber/crawlutron/commit/877129402e7a676cca57c530feda6bb263bb4beb))
* **config:** close settings fail-loud alias hole ([#1406](https://github.com/adambarber/crawlutron/issues/1406)) ([0dd34e9](https://github.com/adambarber/crawlutron/commit/0dd34e95972bfe2499e19860f025598dde38374e))
* **coord:** remove dead clear_all/count_active_all surface ([37db38b](https://github.com/adambarber/crawlutron/commit/37db38b4b867a88e360719699fa089d843d74004)), closes [#1330](https://github.com/adambarber/crawlutron/issues/1330)
* **coord:** reset caller concurrency tracker between tests ([#1330](https://github.com/adambarber/crawlutron/issues/1330)) ([73ac09e](https://github.com/adambarber/crawlutron/commit/73ac09ea9e777814b93e6dd752c174bb6fb1360c))
* **errors:** stabilize quota/validation messages and declare 202 schema ([#1373](https://github.com/adambarber/crawlutron/issues/1373)) ([bb700d4](https://github.com/adambarber/crawlutron/commit/bb700d476967311e35659bc1bc2f1dba2f92c8fc))
* **errors:** stabilize quota/validation messages and declare 202 schema ([#1373](https://github.com/adambarber/crawlutron/issues/1373)) ([#1384](https://github.com/adambarber/crawlutron/issues/1384)) ([bb700d4](https://github.com/adambarber/crawlutron/commit/bb700d476967311e35659bc1bc2f1dba2f92c8fc))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* grouped runtime batch — URL admission, cooldown eviction, tunnel reaping, body cap ([#1497](https://github.com/adambarber/crawlutron/issues/1497)) ([ec4eac8](https://github.com/adambarber/crawlutron/commit/ec4eac867f66447f1ecaa3a3af69840f73ed3824))
* **keys:** generate rotation secrets server-side and close app stores ([#1566](https://github.com/adambarber/crawlutron/issues/1566)) ([65fd431](https://github.com/adambarber/crawlutron/commit/65fd4317eeb596cc7fbbf4eb8b00a74578a619a9))
* **logging:** redact formatted exception text at the JSON sink ([#1820](https://github.com/adambarber/crawlutron/issues/1820)) ([#1824](https://github.com/adambarber/crawlutron/issues/1824)) ([3e8bbe5](https://github.com/adambarber/crawlutron/commit/3e8bbe5e71938b68b2af2bb7903676c5e9d8df41))
* make closed-type dispatch exhaustive under mypy ([#1517](https://github.com/adambarber/crawlutron/issues/1517)) ([5f2cc67](https://github.com/adambarber/crawlutron/commit/5f2cc6771c37e867d7a9ad41f1cc51f58b934689))
* make closed-type dispatch exhaustive under mypy ([#1518](https://github.com/adambarber/crawlutron/issues/1518)) ([8d4609d](https://github.com/adambarber/crawlutron/commit/8d4609da554cac275efd1b69ef17fdaac732dc7c))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([7933f90](https://github.com/adambarber/crawlutron/commit/7933f907f9e6142049bc56a954092befe9266134))
* move the health wire door out of core ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([4aa8103](https://github.com/adambarber/crawlutron/commit/4aa8103db7f4bc78d2b43ab3656f8d6add2cb10f))
* order readiness imports for the ruff gate ([#1249](https://github.com/adambarber/crawlutron/issues/1249)) ([d1ef8f1](https://github.com/adambarber/crawlutron/commit/d1ef8f196b495ac344fff2a2218748bc1372787b))
* **rest:** apply one body deadline to every request receive path ([#1589](https://github.com/adambarber/crawlutron/issues/1589)) ([#1605](https://github.com/adambarber/crawlutron/issues/1605)) ([920c5f7](https://github.com/adambarber/crawlutron/commit/920c5f7f6483d1ba352d71aa519154f15b61c26e))
* **rest:** delete unreachable _serialize_or_reject, restores per-package floor ([#1429](https://github.com/adambarber/crawlutron/issues/1429)) ([25a6853](https://github.com/adambarber/crawlutron/commit/25a68537dd545b642029f7acc5c6cdfc10e871c8))
* **rest:** delete unreachable _serialize_or_reject, restores per-package floor ([#1429](https://github.com/adambarber/crawlutron/issues/1429)) ([a1e1e1b](https://github.com/adambarber/crawlutron/commit/a1e1e1b6932deb362833c93cbbc60834a5030629))
* **rest:** exempt proven keys from the shared IP guess-ledger ([#1342](https://github.com/adambarber/crawlutron/issues/1342)) ([0afca8f](https://github.com/adambarber/crawlutron/commit/0afca8feb936aa446101bb25b4e75c3cc0d538f7))
* **rest:** exempt proven keys from the shared IP guess-ledger ([#1342](https://github.com/adambarber/crawlutron/issues/1342)) ([2da3b10](https://github.com/adambarber/crawlutron/commit/2da3b100ba24ebebab832befd913e535ce181ef9))
* **rest:** log the unhandled 500 once with structured request context ([#1375](https://github.com/adambarber/crawlutron/issues/1375)) ([142f0a7](https://github.com/adambarber/crawlutron/commit/142f0a74168cf1de17d35c7e88ac18b04a8d43af))
* **rest:** log unhandled 500 once with structured request context ([#1375](https://github.com/adambarber/crawlutron/issues/1375)) ([#1383](https://github.com/adambarber/crawlutron/issues/1383)) ([142f0a7](https://github.com/adambarber/crawlutron/commit/142f0a74168cf1de17d35c7e88ac18b04a8d43af))
* **rest:** unwind partially-initialized startup and always run shutdown ([#1591](https://github.com/adambarber/crawlutron/issues/1591)) ([#1612](https://github.com/adambarber/crawlutron/issues/1612)) ([7c5ca0c](https://github.com/adambarber/crawlutron/commit/7c5ca0c538e8e31ed79dac7faf42dc165229455c))
* **safety:** persist throttle cooldowns in a restart-agnostic wall domain ([#1931](https://github.com/adambarber/crawlutron/issues/1931)) ([#1945](https://github.com/adambarber/crawlutron/issues/1945)) ([e8a313f](https://github.com/adambarber/crawlutron/commit/e8a313fc31d9f2839ca0c917d34b2522a5d80a29))
* **service:** a cancelled runner leaves a row something will pick up ([#1782](https://github.com/adambarber/crawlutron/issues/1782)) ([bb40127](https://github.com/adambarber/crawlutron/commit/bb4012710e1b4c2e0b6d31698b55f57ba3801efd))
* **spill-store:** resolve the shared spill store only at the watch-sweep composition root ([#1599](https://github.com/adambarber/crawlutron/issues/1599)) ([365741c](https://github.com/adambarber/crawlutron/commit/365741cf4fb671f30e600a5fe9ef9a5d2fb80399))
* **storage:** encrypt session cookies at rest with a required key ([#1531](https://github.com/adambarber/crawlutron/issues/1531)) ([b1ac7d8](https://github.com/adambarber/crawlutron/commit/b1ac7d85e6997150adc50dcbd17f8014a3d43691))
* **throttle:** enforce anonymous throttle cap, reclaim stale buckets, meter proxy hop ([#981](https://github.com/adambarber/crawlutron/issues/981), [#741](https://github.com/adambarber/crawlutron/issues/741)) ([22b5783](https://github.com/adambarber/crawlutron/commit/22b5783298d3cdb435f499c7fd48edf45d800893))
