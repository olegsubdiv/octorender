import { describe, expect, it, vi } from "vitest";
import { api } from "./api";

const okResponse = (body: unknown = {}) => ({
  ok: true, status: 200, json: async () => body,
});

describe("api", () => {
  it("update actions use local endpoints without accepting a download URL", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({}));
    vi.stubGlobal("fetch", fetchMock);
    await api.checkUpdates();
    await api.installUpdate();
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/updates/check", expect.objectContaining({method: "POST"}));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/updates/install", expect.objectContaining({method: "POST"}));
  });
  it("setJobEnabled POSTs the enabled flag", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ id: "J", enabled: false }));
    vi.stubGlobal("fetch", fetchMock);
    await api.setJobEnabled("J", false);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/jobs/J/enabled",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ enabled: false }) }));
  });

  it("setRender POSTs the on flag", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ on: true }));
    vi.stubGlobal("fetch", fetchMock);
    await api.setRender(true);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/render",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ on: true }) }));
  });

  it("retryJob POSTs a retry action", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ id: "J", status: "QUEUED" }));
    vi.stubGlobal("fetch", fetchMock);
    await api.retryJob("J");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/jobs/J/action",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ action: "retry" }) }));
  });

  it("setPeerRender POSTs the on flag to the peer route", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ on: false }));
    vi.stubGlobal("fetch", fetchMock);
    await api.setPeerRender("NODE2", false);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/peers/NODE2/render",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ on: false }) }));
  });
});
