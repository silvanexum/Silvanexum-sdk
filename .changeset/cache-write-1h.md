---
"@silvanexum/sdk": patch
---

Anthropic 1-hour cache writes are now reported separately (`cacheWrite1hTokens`), so they are priced at 2x input instead of 1.25x. `track()` and `usageFromResponse` read them from the response; pass the field to `record()` if you report usage yourself.
