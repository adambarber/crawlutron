# Changelog

## [0.6.2](https://github.com/adambarber/crawlutron/compare/crawlutron-safe-url-v0.6.1...crawlutron-safe-url-v0.6.2) (2026-12-15)


### Bug Fixes

* **admit,safe-url:** a refused exit keeps the lease, and a query encoding survives redaction ([#1988](https://github.com/adambarber/crawlutron/issues/1988), [#1989](https://github.com/adambarber/crawlutron/issues/1989)) ([a3331ab](https://github.com/adambarber/crawlutron/commit/a3331ab0a4654949d84f8c31a0ad035ecc094fb1))
* **service,mcp:** oldest-issue batch - credential masking, suggestions pacing pin, bounded queue wait, MCP echo bounds ([#747](https://github.com/adambarber/crawlutron/issues/747) [#755](https://github.com/adambarber/crawlutron/issues/755) [#761](https://github.com/adambarber/crawlutron/issues/761) [#749](https://github.com/adambarber/crawlutron/issues/749)) ([#2120](https://github.com/adambarber/crawlutron/issues/2120)) ([bf31caf](https://github.com/adambarber/crawlutron/commit/bf31caf8b3a6d80e29b46e8a51d555c8035948e5))
* **service:** route caller-shaped log values through the redaction door ([#2126](https://github.com/adambarber/crawlutron/issues/2126)) ([#2129](https://github.com/adambarber/crawlutron/issues/2129)) ([cc248cd](https://github.com/adambarber/crawlutron/commit/cc248cdf9f82ab33c53680099666e46a2aa46634))

## [0.6.1](https://github.com/adambarber/crawlutron/compare/crawlutron-safe-url-v0.6.0...crawlutron-safe-url-v0.6.1) (2026-12-07)


### Documentation

* **extract:** document the extraction door's signature and its exported types ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **readme:** rebuild the landing pages from the owner's draft ([#1997](https://github.com/adambarber/crawlutron/issues/1997)) ([#2088](https://github.com/adambarber/crawlutron/issues/2088)) ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))
* **safe-url:** extend the README over the regex guard and the measured refusals ([45655e1](https://github.com/adambarber/crawlutron/commit/45655e1f49774d6ef1a1b56cd44535d1fbe62bd4))

## [0.6.0](https://github.com/adambarber/crawlutron/compare/crawlutron-safe-url-v0.5.0...crawlutron-safe-url-v0.6.0) (2026-12-06)


### Features

* **py312:** lower Python floor to 3.12 (ARC 2) ([#1369](https://github.com/adambarber/crawlutron/issues/1369)) ([197e31c](https://github.com/adambarber/crawlutron/commit/197e31c19e0bd5e7b4c9b026ae6b48d16b66daa3))
* **scope:** replace scope_regex with a typed NormalizedUrl scope ([#1677](https://github.com/adambarber/crawlutron/issues/1677)) ([019b088](https://github.com/adambarber/crawlutron/commit/019b088e55c200f95c369b9f0e0c152041d97a22))


### Bug Fixes

* **ci:** scan job-level reusable workflow calls; delete safe-url shim ([#1596](https://github.com/adambarber/crawlutron/issues/1596), [#1597](https://github.com/adambarber/crawlutron/issues/1597)) ([#1626](https://github.com/adambarber/crawlutron/issues/1626)) ([70120bf](https://github.com/adambarber/crawlutron/commit/70120bf61767ea45108fca946da516354a4ac65b))
* clear CodeQL auth and URL assertion alerts ([#1198](https://github.com/adambarber/crawlutron/issues/1198)) ([8771294](https://github.com/adambarber/crawlutron/commit/877129402e7a676cca57c530feda6bb263bb4beb))
* **deps:** derive safe-url hard-dep contract from manifest ([#1548](https://github.com/adambarber/crawlutron/issues/1548)) ([f9ee2e2](https://github.com/adambarber/crawlutron/commit/f9ee2e2e9fdaf29334e9d17fe7737fbd920cabb9))
* **deps:** derive safe-url hard-dep contract from manifest ([#1548](https://github.com/adambarber/crawlutron/issues/1548)) ([#1559](https://github.com/adambarber/crawlutron/issues/1559)) ([f9ee2e2](https://github.com/adambarber/crawlutron/commit/f9ee2e2e9fdaf29334e9d17fe7737fbd920cabb9))
* **docs:** restore the rendered project layout and admit three invariant modules ([2e5856c](https://github.com/adambarber/crawlutron/commit/2e5856c918122b51b40b361daaf0406929c5a207)), closes [#1648](https://github.com/adambarber/crawlutron/issues/1648)
* **extract:** bound the office scans and strip every construct ([#1819](https://github.com/adambarber/crawlutron/issues/1819)) ([31aee05](https://github.com/adambarber/crawlutron/commit/31aee05fab3b96613f3905f835c49795ab0ddb89))
* **extract:** drop hidden and password control values at collection time ([#1940](https://github.com/adambarber/crawlutron/issues/1940)) ([#1948](https://github.com/adambarber/crawlutron/issues/1948)) ([a5c6f30](https://github.com/adambarber/crawlutron/commit/a5c6f30a38dc42744283604b3020474a2b389a51))
* grouped runtime batch — URL admission, cooldown eviction, tunnel reaping, body cap ([#1497](https://github.com/adambarber/crawlutron/issues/1497)) ([ec4eac8](https://github.com/adambarber/crawlutron/commit/ec4eac867f66447f1ecaa3a3af69840f73ed3824))
* **regex:** make the safe_regex completeness gate total and migrate every re.* site ([#1676](https://github.com/adambarber/crawlutron/issues/1676)) ([1214995](https://github.com/adambarber/crawlutron/commit/1214995c171be594a8201b092ee36b55f9666250))
* **safe_url:** register egress context reset with process_state ([#1618](https://github.com/adambarber/crawlutron/issues/1618)) ([#1622](https://github.com/adambarber/crawlutron/issues/1622)) ([4307080](https://github.com/adambarber/crawlutron/commit/4307080a211e536ea9fd24d44228e8712a5edbf6))
* **safe-url:** freeze NormalizedUrl after construction ([#1600](https://github.com/adambarber/crawlutron/issues/1600)) ([#1613](https://github.com/adambarber/crawlutron/issues/1613)) ([e78aafc](https://github.com/adambarber/crawlutron/commit/e78aafc48be86feed01461f7760865b1205b3853))
* **safe-url:** re-admit policy-crossed NormalizedUrl under the door policy ([#1587](https://github.com/adambarber/crawlutron/issues/1587)) ([#1602](https://github.com/adambarber/crawlutron/issues/1602)) ([caa772d](https://github.com/adambarber/crawlutron/commit/caa772dff9558c0da851342b411a0b0d2d478aea))
* **safe-url:** remove dot segments in NormalizedUrl path canonicalization ([#1731](https://github.com/adambarber/crawlutron/issues/1731)) ([10620fd](https://github.com/adambarber/crawlutron/commit/10620fd1bd09bebc24719f75d84422a7795e24cc))
* **safe-url:** secret-name vocabulary covers authorization/jwt/code/hmac/credentials ([#1533](https://github.com/adambarber/crawlutron/issues/1533)) ([6bbfc53](https://github.com/adambarber/crawlutron/commit/6bbfc537b4bf15be7a09d208a4655d1a68f97d11))
* **safety:** make the log redaction chokepoint safe and linear ([#1414](https://github.com/adambarber/crawlutron/issues/1414)) ([7185ede](https://github.com/adambarber/crawlutron/commit/7185ede0cd73d6d4ce6ca49befb67ab9d54268da))
* **safety:** make the log redaction chokepoint safe and linear ([#1416](https://github.com/adambarber/crawlutron/issues/1416)) ([7185ede](https://github.com/adambarber/crawlutron/commit/7185ede0cd73d6d4ce6ca49befb67ab9d54268da))
* **security:** move deployment vocabulary out of safe-url ([#1534](https://github.com/adambarber/crawlutron/issues/1534)) ([#1564](https://github.com/adambarber/crawlutron/issues/1564)) ([45ec409](https://github.com/adambarber/crawlutron/commit/45ec4096bf8102ceba95f02366390f71dc0633c9))
* **webhook:** mask the whole delivery path at the projection, not a vendor list ([#1815](https://github.com/adambarber/crawlutron/issues/1815)) ([#1845](https://github.com/adambarber/crawlutron/issues/1845)) ([3cf5647](https://github.com/adambarber/crawlutron/commit/3cf5647ecd5e5dc7f1dc30d33b2bd5379fc92fff))


### Performance Improvements

* **safe-url:** single-pass control-char prefilter ([#1132](https://github.com/adambarber/crawlutron/issues/1132)) ([84c9401](https://github.com/adambarber/crawlutron/commit/84c9401776a8bd20e4b28f9e2d36fca6747a44d2))
* **safe-url:** single-pass control-char prefilter in URL admission ([#1132](https://github.com/adambarber/crawlutron/issues/1132)) ([f676613](https://github.com/adambarber/crawlutron/commit/f676613d7e82be2511b1a380785e2ee726cabf23))
