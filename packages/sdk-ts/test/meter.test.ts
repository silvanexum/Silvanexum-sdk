import { test } from "node:test";
import assert from "node:assert/strict";
import { Silvanexum, BudgetExceededError, usageFromResponse } from "../src/index.js";
import type { FetchLike } from "../src/core/http.js";

function mockFetch(handler: (url: string, body: unknown) => { status: number; json?: unknown }) {
  const calls: Array<{ url: string; body: any }> = [];
  const fetch: FetchLike = async (url, init) => {
    const body = init?.body ? JSON.parse(init.body) : undefined;
    calls.push({ url, body });
    const { status, json } = handler(url, body);
    const text = json === undefined ? "" : JSON.stringify(json);
    return { ok: status >= 200 && status < 300, status, headers: { get: () => null }, text: async () => text };
  };
  return { fetch, calls };
}

test("usageFromResponse normalizes OpenAI, Anthropic (cache added back) and Gemini (thoughts as output)", () => {
  assert.deepEqual(usageFromResponse("openai", { usage: { prompt_tokens: 900, completion_tokens: 300, prompt_tokens_details: { cached_tokens: 400 } } }), {
    inputTokens: 900, outputTokens: 300, cacheReadTokens: 400, cacheWriteTokens: 0,
  });
  assert.deepEqual(usageFromResponse("anthropic", { usage: { input_tokens: 100, cache_read_input_tokens: 2000, cache_creation_input_tokens: 500, output_tokens: 640 } }), {
    inputTokens: 2600, outputTokens: 640, cacheReadTokens: 2000, cacheWriteTokens: 500,
  });
  assert.deepEqual(usageFromResponse("google", { usageMetadata: { promptTokenCount: 1500, candidatesTokenCount: 400, thoughtsTokenCount: 100, cachedContentTokenCount: 1000 } }), {
    inputTokens: 1500, outputTokens: 500, cacheReadTokens: 1000, cacheWriteTokens: 0,
  });
});

test("track() passes the result through and reports usage + attribution", async () => {
  const { fetch, calls } = mockFetch(() => ({ status: 200, json: { recorded: 1, costCredits: 0.1 } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  const result = await sx.meter.track("anthropic", "claude-sonnet-5-5", { customer: "acme", agent: "ranker" }, async () => ({
    content: [{ type: "text", text: "hi" }],
    usage: { input_tokens: 5, output_tokens: 7 },
  }));
  assert.equal(result.content[0]!.text, "hi");
  assert.equal(calls[0]!.url, "https://api.test/meter/events");
  const ev = calls[0]!.body.events[0];
  assert.equal(ev.provider, "anthropic");
  assert.equal(ev.inputTokens, 5);
  assert.equal(ev.outputTokens, 7);
  assert.equal(ev.customer, "acme");
  assert.equal(ev.status, "success");
});

test("track() reports errors and rethrows the caller's error; report failures are swallowed", async () => {
  const { fetch, calls } = mockFetch(() => ({ status: 500, json: { error: "boom" } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch, maxRetries: 0 });
  const warn = console.warn;
  console.warn = () => {};
  try {
    await assert.rejects(sx.meter.track("openai", "gpt-4o", {}, async () => { throw new Error("provider down"); }), /provider down/);
  } finally {
    console.warn = warn;
  }
  assert.equal(calls[0]!.body.events[0].status, "error");
});

test("check() resolves allowed:false on 402 and track({check}) never runs the call", async () => {
  const { fetch } = mockFetch((url) =>
    url.endsWith("/meter/check")
      ? { status: 402, json: { allowed: false, error: "budget_exceeded", message: "exhausted" } }
      : { status: 200, json: {} },
  );
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch, maxRetries: 0 });
  assert.deepEqual((await sx.meter.check({ customer: "acme" })).allowed, false);
  let ran = false;
  await assert.rejects(
    sx.meter.track("google", "gemini-2.5-flash", { check: true }, async () => { ran = true; }),
    BudgetExceededError,
  );
  assert.equal(ran, false);
});

test("gateway exposes per-provider base URLs", () => {
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch: mockFetch(() => ({ status: 200 })).fetch });
  assert.equal(sx.gateway.anthropicBaseUrl(), "https://api.test/gateway/anthropic");
  assert.equal(sx.gateway.googleBaseUrl(), "https://api.test/gateway/google");
  assert.equal(sx.gateway.nvidiaBaseUrl(), "https://api.test/gateway/nvidia/v1");
  assert.equal(sx.gateway.nimBaseUrl(), "https://api.test/gateway/nim/v1");
});

test("usageFromResponse reads NVIDIA NIM (hosted and self-hosted) like OpenAI", () => {
  const response = { usage: { prompt_tokens: 1000, completion_tokens: 500, total_tokens: 1500 } };
  const expected = { inputTokens: 1000, outputTokens: 500, cacheReadTokens: 0, cacheWriteTokens: 0 };
  assert.deepEqual(usageFromResponse("nvidia", response), expected);
  assert.deepEqual(usageFromResponse("nim", response), expected);
});

test("reserve() sends a held pre-flight; release() drops the hold", async () => {
  const { fetch, calls } = mockFetch((url) =>
    url.endsWith("/meter/release") ? { status: 200, json: { released: true } } : { status: 200, json: { allowed: true, reservationId: "r-1", heldCredits: 0.4 } },
  );
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  const held = await sx.meter.reserve({ customer: "acme", provider: "openai", model: "gpt-4o", inputTokens: 1000, maxOutputTokens: 500 });
  assert.deepEqual(held, { allowed: true, reservationId: "r-1", heldCredits: 0.4 });
  assert.equal(calls[0]!.url, "https://api.test/meter/check");
  assert.equal(calls[0]!.body.reserve, true);
  assert.equal(calls[0]!.body.maxOutputTokens, 500);
  assert.deepEqual(await sx.meter.release("r-1"), { released: true });
  assert.deepEqual(calls[1]!.body, { reservationId: "r-1" });
});

test("track({ reserve }) holds first and settles the hold with the reported usage", async () => {
  const { fetch, calls } = mockFetch((url) =>
    url.endsWith("/meter/check") ? { status: 200, json: { allowed: true, reservationId: "r-2" } } : { status: 200, json: { recorded: 1, costCredits: 0.1 } },
  );
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  await sx.meter.track("openai", "gpt-4o", { customer: "acme", reserve: { inputTokens: 100, maxOutputTokens: 200 } }, async () => ({
    usage: { prompt_tokens: 90, completion_tokens: 40 },
  }));
  assert.equal(calls[0]!.body.reserve, true);
  assert.equal(calls[0]!.body.model, "gpt-4o");
  assert.equal(calls[1]!.body.events[0].reservationId, "r-2");
});

test("track({ reserve }) throws BudgetExceededError and never runs the call when the hold doesn't fit", async () => {
  const { fetch } = mockFetch(() => ({ status: 402, json: { allowed: false, error: "budget_exceeded", message: "no room" } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch, maxRetries: 0 });
  let ran = false;
  await assert.rejects(
    sx.meter.track("openai", "gpt-4o", { reserve: { projectedCredits: 5 } }, async () => {
      ran = true;
      return {};
    }),
    BudgetExceededError,
  );
  assert.equal(ran, false);
});

test("gateway prices: list, set and delete", async () => {
  const price = { id: "p-1", provider: "other", model: "llama-*", inputUsdPer1M: 0, outputUsdPer1M: 0, cachedInputUsdPer1M: null, gpuHourUsd: 1.2, updatedAt: "2026-11-30T00:00:00Z" };
  const { fetch, calls } = mockFetch((url) => (url.endsWith("/p-1") ? { status: 204 } : url.endsWith("/gateway/prices") ? { status: 200, json: { price, prices: [price] } } : { status: 404 }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  assert.equal((await sx.gateway.setPrice({ provider: "other", model: "llama-*", gpuHourUsd: 1.2 })).price.id, "p-1");
  assert.equal(calls[0]!.body.gpuHourUsd, 1.2);
  assert.equal((await sx.gateway.prices()).prices.length, 1);
  await sx.gateway.deletePrice("p-1");
  assert.equal(calls[2]!.url, "https://api.test/gateway/prices/p-1");
});
