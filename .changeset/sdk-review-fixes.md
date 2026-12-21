---
"@silvanexum/sdk": minor
---

`sx.meter` fixes from an outside code review. `usageFromResponse` now reads the OpenAI Responses API usage shape (`input_tokens` / `output_tokens`), which used to meter as zero. `track()` now meters streams: it hands back the same stream and reports usage from the stream's own events once you finish reading it (OpenAI chat with `include_usage`, OpenAI Responses, Anthropic, Gemini). New `failOpen` option lets the call go ahead with a warning when Silvanexum can't be reached for the check or reserve; the default stays fail-closed. A successful call reported with zero tokens now logs a warning.
