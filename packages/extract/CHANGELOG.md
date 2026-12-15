# Changelog

## [0.7.0](https://github.com/adambarber/crawlutron/compare/crawlutron-extract-v0.6.1...crawlutron-extract-v0.7.0) (2026-12-15)


### Features

* **extract:** a request's css/xpath selection reaches the extractor, and the inert dom method is retired ([#2220](https://github.com/adambarber/crawlutron/issues/2220)) ([#2249](https://github.com/adambarber/crawlutron/issues/2249)) ([7b23b27](https://github.com/adambarber/crawlutron/commit/7b23b273b7e209134839967a758777ba0ae02d34))


### Bug Fixes

* **extract:** a sitemap loc is entity-decoded, a charset is honest, and HTML depth is bounded ([#2095](https://github.com/adambarber/crawlutron/issues/2095), [#2097](https://github.com/adambarber/crawlutron/issues/2097), [#1671](https://github.com/adambarber/crawlutron/issues/1671)) ([d8a195a](https://github.com/adambarber/crawlutron/commit/d8a195a2968c4a842c2eec5d49806df298c8b53b))
* **extract:** the PDF inflate cap bounds its allocation, ATTR serves masked URLs, and srcdoc masks as a document ([#920](https://github.com/adambarber/crawlutron/issues/920)) ([ee2d29c](https://github.com/adambarber/crawlutron/commit/ee2d29c410a450d2daf1dd658d0cd536511dc6e7))
* **json:** refuse non-finite constants and oversized int literals at the wire doors ([#2136](https://github.com/adambarber/crawlutron/issues/2136)) ([#2154](https://github.com/adambarber/crawlutron/issues/2154)) ([4080904](https://github.com/adambarber/crawlutron/commit/40809043bc79767927af5c3f9b20b272c425d72e))

## [0.6.1](https://github.com/adambarber/crawlutron/compare/crawlutron-extract-v0.6.0...crawlutron-extract-v0.6.1) (2026-12-07)


### Bug Fixes

* **tests:** root-cause ten flake families and harden the admission fixture ([#2017](https://github.com/adambarber/crawlutron/issues/2017)) ([#2044](https://github.com/adambarber/crawlutron/issues/2044)) ([a570922](https://github.com/adambarber/crawlutron/commit/a57092233ad8be33fc11e4808b0aee1a39234667))


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.6.0](https://github.com/adambarber/crawlutron/compare/crawlutron-extract-v0.5.0...crawlutron-extract-v0.6.0) (2026-12-06)


### Features

* **invariants:** admit crawlutron_extract to the app-tree surface and derive APP_ROOTS ([#1697](https://github.com/adambarber/crawlutron/issues/1697)) ([6678f0d](https://github.com/adambarber/crawlutron/commit/6678f0d0eb3c662945aa4aff66756e65d29005aa))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))


### Bug Fixes

* **admission:** a refused want is terminal and reported, never a fabricated grant ([#1791](https://github.com/adambarber/crawlutron/issues/1791)) ([4df8db0](https://github.com/adambarber/crawlutron/commit/4df8db0284e30b54b4fbdd0115a98d3eca571b83))
* audit batch — cookie LRU, office shared strings, admission lease, probe cache ([#1539](https://github.com/adambarber/crawlutron/issues/1539)) ([3d9fc2a](https://github.com/adambarber/crawlutron/commit/3d9fc2a82097befb68dba52dfdcac640ed2a3060))
* **boundaries:** reject non-finite numbers at cache, retry, and extraction ([#1593](https://github.com/adambarber/crawlutron/issues/1593)) ([#1617](https://github.com/adambarber/crawlutron/issues/1617)) ([a49a312](https://github.com/adambarber/crawlutron/commit/a49a312970ecb080a7737f0d0a69a429347cbca5))
* **ci:** harden CI triggers and supply-chain gates ([#1204](https://github.com/adambarber/crawlutron/issues/1204)) ([#1231](https://github.com/adambarber/crawlutron/issues/1231)) ([7a7710a](https://github.com/adambarber/crawlutron/commit/7a7710add344214d3cde444884ccc001f6d01aa1))
* correct cookie eviction, office shared strings, and lease cleanup ([#1519](https://github.com/adambarber/crawlutron/issues/1519), [#1520](https://github.com/adambarber/crawlutron/issues/1520), [#1522](https://github.com/adambarber/crawlutron/issues/1522)) ([abcfc9e](https://github.com/adambarber/crawlutron/commit/abcfc9ef3e0dfbfe20e94cd511e505c2b66a1d93))
* **docs:** judge a doc path claim by the tracked tree, not the filesystem ([#1848](https://github.com/adambarber/crawlutron/issues/1848)) ([c124392](https://github.com/adambarber/crawlutron/commit/c124392a1903fdf1076d9e8a787d492045f45f26))
* **extract:** add CSV/XML byte-cap pre-checks, align JSON depth root convention ([#1440](https://github.com/adambarber/crawlutron/issues/1440)) ([67adc59](https://github.com/adambarber/crawlutron/commit/67adc59bbf5a32e336df0730b64d22dac5d7ca46))
* **extract:** add CSV/XML byte-cap pre-checks, align JSON depth root convention ([#1440](https://github.com/adambarber/crawlutron/issues/1440)) ([ff5eab7](https://github.com/adambarber/crawlutron/commit/ff5eab75303149aade24be47c2e8661f639f9647))
* **extract:** backtrack every matching ancestor in css selector matching ([#1595](https://github.com/adambarber/crawlutron/issues/1595)) ([#1627](https://github.com/adambarber/crawlutron/issues/1627)) ([8115590](https://github.com/adambarber/crawlutron/commit/8115590842c3064296c3cdd4c6db7124758a4498))
* **extract:** bound pages and frames on every path and derive the documented limits ([#1263](https://github.com/adambarber/crawlutron/issues/1263), [#1162](https://github.com/adambarber/crawlutron/issues/1162)) ([#1640](https://github.com/adambarber/crawlutron/issues/1640)) ([a0c0774](https://github.com/adambarber/crawlutron/commit/a0c0774ef8bdac48ab3dd8ed66e653a74a6a5e76))
* **extract:** bound the office scans and strip every construct ([#1819](https://github.com/adambarber/crawlutron/issues/1819)) ([31aee05](https://github.com/adambarber/crawlutron/commit/31aee05fab3b96613f3905f835c49795ab0ddb89))
* **extract:** bound zip member and pdf stream inflation ([#1263](https://github.com/adambarber/crawlutron/issues/1263)) ([9718909](https://github.com/adambarber/crawlutron/commit/9718909e28de13ac017b43850d8ccba3812bbe7e))
* **extract:** bound zip member and pdf stream inflation ([#1263](https://github.com/adambarber/crawlutron/issues/1263)) ([affdfa9](https://github.com/adambarber/crawlutron/commit/affdfa90e87d40cb13bb97ba76a1577025b253f5))
* **extract:** clamp table colspan/rowspan to declared caps at parse site ([#1669](https://github.com/adambarber/crawlutron/issues/1669)) ([f9236b3](https://github.com/adambarber/crawlutron/commit/f9236b30bcfbdb9a66e9c02a9d5ea9b7bfb181cc))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* **extraction:** cap frame/form diagnostics at ExtractLimits ([#1162](https://github.com/adambarber/crawlutron/issues/1162)) ([5a48384](https://github.com/adambarber/crawlutron/commit/5a48384d02c6827b936f31a15b88e28635e851af))
* **extraction:** cap frame/form diagnostics at ExtractLimits ([#1162](https://github.com/adambarber/crawlutron/issues/1162)) ([a459f5d](https://github.com/adambarber/crawlutron/commit/a459f5d252f439b1db59cffbd4dca174d82ceec8))
* **extraction:** one post-fetch parse with base-identical truncation fallback ([#1574](https://github.com/adambarber/crawlutron/issues/1574), [#1575](https://github.com/adambarber/crawlutron/issues/1575)) ([#1585](https://github.com/adambarber/crawlutron/issues/1585)) ([6fb51dd](https://github.com/adambarber/crawlutron/commit/6fb51dd50ee25d5af1290e094cfacc85b3c3d73b))
* **extract:** keep sitemap tag scanning linear on untrusted XML ([#1827](https://github.com/adambarber/crawlutron/issues/1827)) ([f156a73](https://github.com/adambarber/crawlutron/commit/f156a7370772580b8e6c6857d3f211eac77ff527)), closes [#1796](https://github.com/adambarber/crawlutron/issues/1796)
* **extract:** make boilerplate check O(1) ([#1261](https://github.com/adambarber/crawlutron/issues/1261)) ([07ebe75](https://github.com/adambarber/crawlutron/commit/07ebe755dd18cdc4f7525a252014d0367df81a1c))
* **extract:** make boilerplate check O(1) via running depth counter ([#1261](https://github.com/adambarber/crawlutron/issues/1261)) ([0d50de6](https://github.com/adambarber/crawlutron/commit/0d50de6399dbd845e04446709e7c0474415c70e9))
* **extract:** refuse deep JSON before parsing, never raise RecursionError ([f63cf8f](https://github.com/adambarber/crawlutron/commit/f63cf8fae03432eccaafb78a35d40e7f8ea0cb56)), closes [#1270](https://github.com/adambarber/crawlutron/issues/1270)
* **extract:** refuse deep JSON before parsing, never raise RecursionError ([#1270](https://github.com/adambarber/crawlutron/issues/1270)) ([34abfd5](https://github.com/adambarber/crawlutron/commit/34abfd52a514f58d7b5220a7d73246cb7ff790ca))
* **extract:** replace XML tag-count regex with strict lxml parse ([#1356](https://github.com/adambarber/crawlutron/issues/1356)) ([58047a3](https://github.com/adambarber/crawlutron/commit/58047a3d01fce78e2830432789ddff8d6a3917a5))
* **extract:** replace XML tag-count regex with strict lxml parse ([#1356](https://github.com/adambarber/crawlutron/issues/1356)) ([#1360](https://github.com/adambarber/crawlutron/issues/1360)) ([58047a3](https://github.com/adambarber/crawlutron/commit/58047a3d01fce78e2830432789ddff8d6a3917a5))
* **extract:** report capped forms everywhere and never re-send a landed POST ([#1645](https://github.com/adambarber/crawlutron/issues/1645), [#1643](https://github.com/adambarber/crawlutron/issues/1643)) ([#1655](https://github.com/adambarber/crawlutron/issues/1655)) ([4648c2d](https://github.com/adambarber/crawlutron/commit/4648c2d1aa454fc00b0da3fc3634e9e069911319))
* **extract:** support descendant combinators and strict An+B :nth-child() ([33bd8d9](https://github.com/adambarber/crawlutron/commit/33bd8d9f690f95ddb2382a86f8747749b2788e45))
* **extract:** support descendant combinators and strict An+B nth-child ([#1269](https://github.com/adambarber/crawlutron/issues/1269)) ([e33fd57](https://github.com/adambarber/crawlutron/commit/e33fd57a6b7a7118e7d32dae33ffb78f3fd0ae0a))
* JSON deserialization admit-or-refuse door ([#1409](https://github.com/adambarber/crawlutron/issues/1409)) ([397c28c](https://github.com/adambarber/crawlutron/commit/397c28c053f95477269f2be44e8e32450165a3ac))
* make closed-type dispatch exhaustive under mypy ([#1517](https://github.com/adambarber/crawlutron/issues/1517)) ([5f2cc67](https://github.com/adambarber/crawlutron/commit/5f2cc6771c37e867d7a9ad41f1cc51f58b934689))
* make closed-type dispatch exhaustive under mypy ([#1518](https://github.com/adambarber/crawlutron/issues/1518)) ([8d4609d](https://github.com/adambarber/crawlutron/commit/8d4609da554cac275efd1b69ef17fdaac732dc7c))
* **regex:** make the safe_regex completeness gate total and migrate every re.* site ([#1676](https://github.com/adambarber/crawlutron/issues/1676)) ([1214995](https://github.com/adambarber/crawlutron/commit/1214995c171be594a8201b092ee36b55f9666250))
* **transport:** one monotonic budget for document admission and parse ([#1672](https://github.com/adambarber/crawlutron/issues/1672)) ([eded1a7](https://github.com/adambarber/crawlutron/commit/eded1a7ebd99005ebca5d056af378b28376d1580))


### Performance Improvements

* **extract:** linear sitemap depth state machine ([#1273](https://github.com/adambarber/crawlutron/issues/1273)) ([e0df327](https://github.com/adambarber/crawlutron/commit/e0df327d2fa3807e5a8d3b38cf4fec24313f9922))
* **extract:** replace sitemap prefix rescan with linear depth state machine ([#1273](https://github.com/adambarber/crawlutron/issues/1273)) ([211f04f](https://github.com/adambarber/crawlutron/commit/211f04f2cdba9eb438c5ecad55a01ed0b293768a))


### Documentation

* reworded docs/test-harness-map.md:53 so the `_parse_budget` row no longer ([828dde7](https://github.com/adambarber/crawlutron/commit/828dde7a61c1ce2ad43eaee3a958dc96e54d4b79))
