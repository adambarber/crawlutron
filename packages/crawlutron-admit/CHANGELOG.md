# Changelog

## [0.2.2](https://github.com/adambarber/crawlutron/compare/crawlutron-admit-v0.2.1...crawlutron-admit-v0.2.2) (2026-12-15)


### Bug Fixes

* **admission:** a measured loop lag reaches the kernel, and one gate carries the probe ([#1145](https://github.com/adambarber/crawlutron/issues/1145)) ([c6d7ae6](https://github.com/adambarber/crawlutron/commit/c6d7ae66db731e77a8a6b2ea641f3668507562e6))
* **admission:** robots-drain stall progress and the gauge thread-safety contract ([#983](https://github.com/adambarber/crawlutron/issues/983), [#938](https://github.com/adambarber/crawlutron/issues/938)) ([#2198](https://github.com/adambarber/crawlutron/issues/2198)) ([4ad31b2](https://github.com/adambarber/crawlutron/commit/4ad31b21a910d30a71de98d9071c360e541cbf80))
* **admit,safe-url:** a refused exit keeps the lease, and a query encoding survives redaction ([#1988](https://github.com/adambarber/crawlutron/issues/1988), [#1989](https://github.com/adambarber/crawlutron/issues/1989)) ([a3331ab](https://github.com/adambarber/crawlutron/commit/a3331ab0a4654949d84f8c31a0ad035ecc094fb1))

## [0.2.1](https://github.com/adambarber/crawlutron/compare/crawlutron-admit-v0.2.0...crawlutron-admit-v0.2.1) (2026-12-07)


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.2.0](https://github.com/adambarber/crawlutron/compare/crawlutron-admit-v0.1.0...crawlutron-admit-v0.2.0) (2026-12-06)


### Features

* **admit:** add process-scope TaskScope and migrate lifecycle callers ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([89e20e2](https://github.com/adambarber/crawlutron/commit/89e20e2504d49507070c330b4960ce8fdafad823))
* **admit:** add process-scope TaskScope and migrate lifecycle callers ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([89e20e2](https://github.com/adambarber/crawlutron/commit/89e20e2504d49507070c330b4960ce8fdafad823))
* **admit:** add pure TaskScope spawn/stop mechanism ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([4c2798e](https://github.com/adambarber/crawlutron/commit/4c2798eea0c3b589d63bb53d53e58294465365c2))
* **admit:** add pure TaskScope spawn/stop mechanism ([#1401](https://github.com/adambarber/crawlutron/issues/1401)) ([#1403](https://github.com/adambarber/crawlutron/issues/1403)) ([4c2798e](https://github.com/adambarber/crawlutron/commit/4c2798eea0c3b589d63bb53d53e58294465365c2))
* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))


### Bug Fixes

* **admit:** keep saturation transient and never lock out after release ([#953](https://github.com/adambarber/crawlutron/issues/953), [#1146](https://github.com/adambarber/crawlutron/issues/1146)) ([603092c](https://github.com/adambarber/crawlutron/commit/603092caeb01ab4d128a05864e88e135ab60e5b6))
* **admit:** refuse zero cold probes, read current RSS, and keep I/O off the gate lock ([#957](https://github.com/adambarber/crawlutron/issues/957), [#1158](https://github.com/adambarber/crawlutron/issues/1158), [#1142](https://github.com/adambarber/crawlutron/issues/1142)) ([#1661](https://github.com/adambarber/crawlutron/issues/1661)) ([7555d9e](https://github.com/adambarber/crawlutron/commit/7555d9efdd843df5f7a7ab92a187ceaa088959e9))
* **admit:** release task slots only on completion and never overlap a stopped runner with its replacement ([#1590](https://github.com/adambarber/crawlutron/issues/1590)) ([#1614](https://github.com/adambarber/crawlutron/issues/1614)) ([f1c6d4f](https://github.com/adambarber/crawlutron/commit/f1c6d4f5cd434a5e6c3e97d5c6c657e690c73028))
* **admit:** restore CPU-riding HTTP lane and clear review findings ([#1177](https://github.com/adambarber/crawlutron/issues/1177)) ([92c3f31](https://github.com/adambarber/crawlutron/commit/92c3f31235f7a2c200a58da902112d1b02636473))
* **admit:** use RuntimeError for lease corruption guards ([#964](https://github.com/adambarber/crawlutron/issues/964)) ([355c5b3](https://github.com/adambarber/crawlutron/commit/355c5b3c414cdfac73ba535bd2d7da47098e4525))
* **admit:** use RuntimeError for lease corruption guards ([#964](https://github.com/adambarber/crawlutron/issues/964)) ([355c5b3](https://github.com/adambarber/crawlutron/commit/355c5b3c414cdfac73ba535bd2d7da47098e4525))
* **classify:** derive the corroboration set from the classifier instead of re-listing it ([#1818](https://github.com/adambarber/crawlutron/issues/1818)) ([e54533c](https://github.com/adambarber/crawlutron/commit/e54533c9d5aaf0764976aab9d8c61e6ddbae1bfb))
* **jobs:** no wedged RUNNING rows and no unbounded shutdown waits ([#1642](https://github.com/adambarber/crawlutron/issues/1642), [#1644](https://github.com/adambarber/crawlutron/issues/1644)) ([#1654](https://github.com/adambarber/crawlutron/issues/1654)) ([5695300](https://github.com/adambarber/crawlutron/commit/569530099bed8da03513e4fddceba281c42c6ceb))
