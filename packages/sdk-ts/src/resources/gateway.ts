import type { HttpClient } from "../core/http.js";

export interface GatewayUsageBreakdownRow {
  key: string | null;
  spentCredits: number;
  calls: number;
}

export interface GatewayUsage {
  totals: { spentCredits: number; calls: number };
  byModel: GatewayUsageBreakdownRow[];
  byAgent: GatewayUsageBreakdownRow[];
  byCustomer: GatewayUsageBreakdownRow[];
  recent: Array<{
    id: string;
    /** "gateway" (proxied) or "sdk" (reported via sx.meter). */
    source: string;
    provider: string;
    model: string;
    inputTokens: number;
    outputTokens: number;
    cacheReadTokens: number;
    cacheWriteTokens: number;
    /** The part of cacheWriteTokens written with a 1-hour TTL. */
    cacheWrite1hTokens?: number;
    costCredits: string;
    status: string;
    traceId: string | null;
    agent: string | null;
    customer: string | null;
    /** True when the stream ended before the provider's final usage: tokens are estimated (~4 chars/token). */
    usageEstimated: boolean;
    createdAt: string;
  }>;
}

/**
 * Agent FinOps — zero-code spend capture via the gateway. `sx.gateway.*`
 *
 * Point your provider SDK's base URL at the matching method below and use your
 * Silvanexum API key as its key; every call (streaming or not) is metered on
 * your BYO provider key and counts toward org budgets. Optional headers
 * attribute a call: `x-silvanexum-customer`, `x-silvanexum-agent`,
 * `x-silvanexum-trace`:
 *
 * ```ts
 * import OpenAI from "openai";
 * const openai = new OpenAI({
 *   baseURL: sx.gateway.openaiBaseUrl(),
 *   apiKey: process.env.SILVANEXUM_API_KEY,
 *   defaultHeaders: { "x-silvanexum-trace": traceId },
 * });
 * ```
 *
 * Requires the gateway to be enabled on the deployment (GATEWAY_ENABLED). Rather
 * not proxy? Use `sx.meter` (SDK-only mode) instead.
 */
export class GatewayResource {
  constructor(private readonly http: HttpClient) {}

  /** Base URL to set as your OpenAI client's `baseURL`. */
  openaiBaseUrl(): string {
    return `${this.http.baseUrl}/gateway/openai/v1`;
  }

  /** Base URL for the Anthropic SDK's `baseURL` (Messages API). */
  anthropicBaseUrl(): string {
    return `${this.http.baseUrl}/gateway/anthropic`;
  }

  /** Base URL for Gemini (`generateContent` / `streamGenerateContent`). */
  googleBaseUrl(): string {
    return `${this.http.baseUrl}/gateway/google`;
  }

  /**
   * Base URL for NVIDIA NIM on the hosted API catalog (build.nvidia.com), set as
   * an OpenAI client's `baseURL`. Metered on the org's stored `nvapi-` key.
   */
  nvidiaBaseUrl(): string {
    return `${this.http.baseUrl}/gateway/nvidia/v1`;
  }

  /** Base URL for the deployment's self-hosted NIM (OpenAI client `baseURL`). */
  nimBaseUrl(): string {
    return `${this.http.baseUrl}/gateway/nim/v1`;
  }

  /** 30-day totals, per-model/agent/customer breakdowns and recent calls. */
  async usage(): Promise<GatewayUsage> {
    return this.http.request<GatewayUsage>({ method: "GET", path: "/gateway/usage" });
  }

  /** Your org's own model prices (they override the built-in table for gateway and `sx.meter` calls). */
  async prices(): Promise<{ prices: ModelPrice[] }> {
    return this.http.request({ method: "GET", path: "/gateway/prices" });
  }

  /**
   * Set your price for a model, e.g. a self-hosted or edge model priced by your
   * own hardware. `model` is an exact id or a prefix ending in `*`; `provider`
   * defaults to `"*"` (any). Replaces an existing price for the same pair.
   *
   * ```ts
   * await sx.gateway.setPrice({ provider: "other", model: "llama-3.1-*", gpuHourUsd: 1.2 });
   * ```
   */
  async setPrice(input: ModelPriceInput): Promise<{ price: ModelPrice }> {
    return this.http.request({ method: "PUT", path: "/gateway/prices", body: input });
  }

  /** Remove one of your prices; that model falls back to the built-in table. */
  async deletePrice(id: string): Promise<void> {
    await this.http.request({ method: "DELETE", path: `/gateway/prices/${encodeURIComponent(id)}` });
  }
}

export interface ModelPriceInput {
  /** A provider name, or "*" for any provider (default). */
  provider?: "openai" | "anthropic" | "google" | "nvidia" | "nim" | "other" | "*";
  /** An exact model id, or a prefix ending in "*". */
  model: string;
  inputUsdPer1M?: number;
  outputUsdPer1M?: number;
  cachedInputUsdPer1M?: number | null;
  /** USD per GPU hour, charged on each call's wall-clock time. */
  gpuHourUsd?: number | null;
}

export interface ModelPrice {
  id: string;
  provider: string;
  model: string;
  inputUsdPer1M: number;
  outputUsdPer1M: number;
  cachedInputUsdPer1M: number | null;
  gpuHourUsd: number | null;
  updatedAt: string;
}
