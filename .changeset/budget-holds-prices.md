---
"@silvanexum/sdk": minor
---

Hard budget caps and org model prices. `sx.meter.reserve()` holds a call's worst-case cost against block budgets so parallel calls can't overshoot, `sx.meter.release()` drops a hold, `record()` events take `reservationId` to settle one, and `track()` takes `reserve: { inputTokens, maxOutputTokens }` to do it all around a call. `sx.gateway.prices()`, `setPrice()` and `deletePrice()` set your own per-token or per-GPU-hour price for any model, e.g. self-hosted and edge models. Generated types are refreshed from the live API (NVIDIA provider, agent_key / customer budget scopes).
