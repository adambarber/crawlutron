# Changelog

## [0.6.1](https://github.com/adambarber/crawlutron/compare/crawlutron-sdk-v0.6.0...crawlutron-sdk-v0.6.1) (2026-12-07)


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.6.0](https://github.com/adambarber/crawlutron/compare/crawlutron-sdk-v0.5.0...crawlutron-sdk-v0.6.0) (2026-12-06)


### Features

* **invariants:** admit crawlutron_extract to the app-tree surface and derive APP_ROOTS ([#1697](https://github.com/adambarber/crawlutron/issues/1697)) ([6678f0d](https://github.com/adambarber/crawlutron/commit/6678f0d0eb3c662945aa4aff66756e65d29005aa))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))


### Bug Fixes

* **boundaries:** reject non-finite numbers at cache, retry, and extraction ([#1593](https://github.com/adambarber/crawlutron/issues/1593)) ([#1617](https://github.com/adambarber/crawlutron/issues/1617)) ([a49a312](https://github.com/adambarber/crawlutron/commit/a49a312970ecb080a7737f0d0a69a429347cbca5))
* **ci:** harden CI triggers and supply-chain gates ([#1204](https://github.com/adambarber/crawlutron/issues/1204)) ([#1231](https://github.com/adambarber/crawlutron/issues/1231)) ([7a7710a](https://github.com/adambarber/crawlutron/commit/7a7710add344214d3cde444884ccc001f6d01aa1))
* **extract:** report capped forms everywhere and never re-send a landed POST ([#1645](https://github.com/adambarber/crawlutron/issues/1645), [#1643](https://github.com/adambarber/crawlutron/issues/1643)) ([#1655](https://github.com/adambarber/crawlutron/issues/1655)) ([4648c2d](https://github.com/adambarber/crawlutron/commit/4648c2d1aa454fc00b0da3fc3634e9e069911319))
* **sdk:** bind max_wait to one deadline so fetches and sleeps are bounded ([#1594](https://github.com/adambarber/crawlutron/issues/1594)) ([#1625](https://github.com/adambarber/crawlutron/issues/1625)) ([0ea0c46](https://github.com/adambarber/crawlutron/commit/0ea0c4686197a133527f9616dd6441d833a06abf))
* **service:** make the first run work outside the image ([#1755](https://github.com/adambarber/crawlutron/issues/1755)) ([2cea112](https://github.com/adambarber/crawlutron/commit/2cea11245cc0d67f6cdfe0b3838ce4cc34a87139))
