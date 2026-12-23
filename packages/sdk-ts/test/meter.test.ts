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

test("usageFromResponse reads the OpenAI Responses API usage shape", () => {
  assert.deepEqual(usageFromResponse("openai", { usage: { input_tokens: 1200, output_tokens: 350, input_tokens_details: { cached_tokens: 800 } } }), {
    inputTokens: 1200, outputTokens: 350, cacheReadTokens: 800, cacheWriteTokens: 0,
  });
});

async function* chunks<T>(items: T[]) {
  for (const i of items) yield i;
}

test("track() meters a stream once it is consumed, and returns the same stream object", async () => {
  const { fetch, calls } = mockFetch(() => ({ status: 200, json: { recorded: 1, costCredits: 0.1 } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  const source = Object.assign(
    chunks([
      { type: "message_start", message: { usage: { input_tokens: 50, cache_read_input_tokens: 10, output_tokens: 1 } } },
      { type: "content_block_delta", delta: { text: "hi" } },
      { type: "message_delta", usage: { output_tokens: 42 } },
    ]),
    { controller: "kept" },
  );
  const stream = await sx.meter.track("anthropic", "claude-sonnet-5-5", { customer: "acme" }, async () => source);
  assert.equal((stream as any).controller, "kept");
  assert.equal(calls.length, 0, "nothing reported before the stream is read");
  const seen: unknown[] = [];
  for await (const c of stream) seen.push(c);
  assert.equal(seen.length, 3);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.events[0].inputTokens, 60);
  assert.equal(calls[0].body.events[0].outputTokens, 42);
});

test("track() meters an OpenAI Responses stream from response.completed", async () => {
  const { fetch, calls } = mockFetch(() => ({ status: 200, json: { recorded: 1, costCredits: 0.1 } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  const stream = await sx.meter.track("openai", "gpt-5", {}, async () =>
    chunks([{ type: "response.output_text.delta" }, { type: "response.completed", response: { usage: { input_tokens: 7, output_tokens: 9 } } }]),
  );
  for await (const _ of stream) { /* drain */ }
  assert.equal(calls[0].body.events[0].inputTokens, 7);
  assert.equal(calls[0].body.events[0].outputTokens, 9);
});

test("track() fails closed by default when Silvanexum is down, and failOpen lets the call run", async () => {
  const { fetch, calls } = mockFetch((url) => (url.endsWith("/meter/check") ? { status: 503, json: { error: "unavailable" } } : { status: 200, json: { recorded: 1, costCredits: 0 } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch, maxRetries: 0 });
  const warn = console.warn;
  console.warn = () => {};
  try {
    let ran = false;
    await assert.rejects(sx.meter.track("openai", "gpt-5", { check: true }, async () => { ran = true; }));
    assert.equal(ran, false);
    const out = await sx.meter.track("openai", "gpt-5", { check: true, failOpen: true }, async () => ({ usage: { prompt_tokens: 3, completion_tokens: 4 } }));
    assert.equal((out as any).usage.prompt_tokens, 3);
    assert.ok(calls.some((c) => c.url.endsWith("/meter/events")));
  } finally {
    console.warn = warn;
  }
});

test("failOpen still throws on a real budget block", async () => {
  const { fetch } = mockFetch(() => ({ status: 402, json: { allowed: false, message: "no room" } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch, maxRetries: 0 });
  await assert.rejects(sx.meter.track("openai", "gpt-5", { check: true, failOpen: true }, async () => 1), BudgetExceededError);
});

test("Anthropic 1-hour cache writes are reported separately, from a response and from a stream", async () => {
  const usage = {
    input_tokens: 100, output_tokens: 1, cache_creation_input_tokens: 500,
    cache_creation: { ephemeral_5m_input_tokens: 200, ephemeral_1h_input_tokens: 300 },
  };
  const expected = { inputTokens: 600, outputTokens: 1, cacheReadTokens: 0, cacheWriteTokens: 500, cacheWrite1hTokens: 300 };
  assert.deepEqual(usageFromResponse("anthropic", { usage }), expected);

  const { fetch, calls } = mockFetch(() => ({ status: 200, json: { recorded: 1, costCredits: 0.1 } }));
  const sx = new Silvanexum({ apiKey: "sx_test", baseUrl: "https://api.test", fetch });
  const stream = await sx.meter.track("anthropic", "claude-sonnet-5-5", {}, async () =>
    (async function* () {
      yield { type: "message_start", message: { usage } };
      yield { type: "message_delta", usage: { output_tokens: 40 } };
    })(),
  );
  for await (const _ of stream);
  const [event] = (calls[0]!.body as { events: Array<Record<string, unknown>> }).events;
  assert.equal(event!.cacheWriteTokens, 500);
  assert.equal(event!.cacheWrite1hTokens, 300);
  assert.equal(event!.outputTokens, 40);
});
