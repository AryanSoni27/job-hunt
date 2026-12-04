import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, http, toApiError } from "@/lib/api";

function axiosError(status?: number, detail?: unknown): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
  const response = status
    ? { status, statusText: "", headers: {}, config, data: detail === undefined ? {} : { detail } }
    : undefined;
  return new AxiosError("failed", "ERR", config, undefined, response);
}

describe("toApiError", () => {
  it("reports an unreachable backend as a network error", () => {
    const err = toApiError(axiosError());
    expect(err.kind).toBe("network");
    expect(err.message).toMatch(/Is the backend running/);
  });

  it("flattens FastAPI validation details with field locations", () => {
    const err = toApiError(axiosError(422, [{ loc: ["query", "limit"], msg: "too big" }, { loc: ["body", "status"], msg: "bad" }]));
    expect(err.kind).toBe("validation");
    expect(err.messages).toEqual(["limit: too big", "status: bad"]);
    expect(err.message).toBe("limit: too big");
  });

  it("maps 404, 409 and 5xx", () => {
    expect(toApiError(axiosError(404, "Job not found"))).toMatchObject({ kind: "not_found", message: "Job not found" });
    expect(toApiError(axiosError(409, "Already tracked"))).toMatchObject({ kind: "conflict", status: 409 });
    const server = toApiError(axiosError(500, "Traceback ..."));
    expect(server.kind).toBe("server");
    expect(server.message).not.toMatch(/Traceback/);
  });

  it("passes ApiError through unchanged", () => {
    const e = new ApiError("conflict", "x");
    expect(toApiError(e)).toBe(e);
  });
});

describe("api client", () => {
  const original = http.defaults.adapter;
  afterEach(() => { http.defaults.adapter = original; });

  it("drops empty query parameters", async () => {
    const seen: unknown[] = [];
    http.defaults.adapter = async (config) => {
      seen.push(config.params);
      return { data: { total: 0, limit: 25, offset: 0, items: [] }, status: 200, statusText: "OK", headers: {}, config };
    };
    await api.jobs({ q: "", country: "India", min_score: null, location: undefined, limit: 25 });
    expect(seen[0]).toEqual({ country: "India", limit: 25 });
  });

  it("rejects with a normalized ApiError", async () => {
    http.defaults.adapter = vi.fn(async (config: InternalAxiosRequestConfig) => {
      throw new AxiosError("bad", "ERR", config, undefined,
        { status: 404, statusText: "", headers: {}, config, data: { detail: "Job not found" } });
    });
    await expect(api.job("x")).rejects.toMatchObject({ name: "ApiError", kind: "not_found" });
  });
});
