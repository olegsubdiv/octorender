import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { setLang, t } from "../../strings";
import type { FrameInfo, NetContext } from "../../types";
import { frameDelivery, frameDetailTitle, frameDuration, frameDurationLabel, frameNode,
  frameRows, frameTime, previewFrame } from "./frame-details";
import FrameMap from "./FrameMap";
import FrameDetails from "./FrameDetails";

setLang("en");
const frame = (fields: Partial<FrameInfo> = {}): FrameInfo => ({
  frame: 7, status: "DONE", output_file: null, ...fields,
});
const net: NetContext = {
  self: { node_id: "self", name: "Studio" }, selfActiveJobId: null,
  peers: [
    { node_id: "remote", name: "Worker", address: "", api_port: 8720, online: true, last_seen: 0 },
    { node_id: "offline", name: "Old worker", address: "", api_port: 8720, online: false, last_seen: 0 },
  ],
};

describe("frame duration and timestamps", () => {
  it("uses this frame's timestamps and retains seconds after an hour", () => {
    const f = frame({ started_at: 100, finished_at: 3762.25 });
    expect(frameDuration(f)).toBe(3662.25);
    expect(frameDurationLabel(f)).toBe("1:01:02");
  });
  it("updates running elapsed using now, ignores an old finish timestamp", () => {
    const f = frame({ status: "RENDERING", started_at: 100, finished_at: 110 });
    expect(frameDuration(f, 124)).toBe(24);
    expect(frameDuration(f, 125)).toBe(25);
  });
  it("does not invent durations for imported files or pending rows", () => {
    expect(frameDuration(frame({ finished_at: 200 }))).toBeNull();
    expect(frameDuration(frame({ status: "PENDING" }))).toBeNull();
    expect(frameDuration(frame({ started_at: 100 }))).toBeNull();
    expect(frameDurationLabel(frame())).toBe("—");
  });
  it.each([null, undefined, NaN, Infinity, -1, 1e30])("rejects invalid time %s", (time) => {
    expect(frameDuration(frame({ started_at: time, finished_at: 100 }))).toBeNull();
    expect(frameDuration(frame({ started_at: 0, finished_at: time }))).toBeNull();
    expect(frameTime(time)).toBe("—");
  });
  it("rejects end before start, including future-clock elapsed", () => {
    expect(frameDuration(frame({ started_at: 20, finished_at: 10 }))).toBeNull();
    expect(frameDuration(frame({ status: "RENDERING", started_at: 20 }), 10)).toBeNull();
  });
  it("formats completion as the user's local date and time", () => {
    expect(frameTime(1700000000)).toBe(new Date(1700000000000).toLocaleString());
  });
});

describe("frame worker and delivery metadata", () => {
  it("resolves self, online peers and retained offline peers", () => {
    expect(frameNode(frame({ node_id: "self" }), net)).toBe(`Studio · ${t("thisPcSuffix")}`);
    expect(frameNode(frame({ node_id: "remote" }), net)).toBe("Worker");
    expect(frameNode(frame({ node_id: "offline" }), net)).toBe(`Old worker · ${t("workerOffline")}`);
  });
  it("shows a short ID with offline for a node absent from current peers", () => {
    expect(frameNode(frame({ node_id: "1234567890abcdef" }), net)).toBe(`12345678 · ${t("workerOffline")}`);
    expect(frameNode(frame(), net)).toBe("—");
  });
  it("never infers local file existence from a replicated output path", () => {
    const f = frame({ node_id: "remote", output_file: "D:/other/0007.png", delivered: 0 });
    expect(frameDelivery(f, net)).toBe(t("frameInfoAwaiting"));
    expect(frameDelivery({ ...f, delivered: 1 }, net)).toBe(t("frameInfoDelivered"));
    expect(frameDelivery({ ...f, delivered: undefined }, net)).toBe("—");
  });
  it("shows local worker delivery for a foreign job and omits owner-produced delivery", () => {
    const localWorkerFrame = frame({ node_id: "self", delivered: 0 });
    expect(frameDelivery(localWorkerFrame, net, "remote")).toBe(t("frameInfoAwaiting"));
    expect(frameDelivery({ ...localWorkerFrame, delivered: 1 }, net, "remote")).toBe(t("frameInfoDelivered"));
    expect(frameDelivery({ ...localWorkerFrame, delivered: undefined }, net, "remote")).toBe("—");
    expect(frameDelivery(frame({ node_id: "remote", delivered: 1 }), net, "remote")).toBeNull();
    expect(frameDelivery(localWorkerFrame, net, "self")).toBeNull();
    expect(frameRows(localWorkerFrame, net, "remote")).toContainEqual([t("frameInfoDelivery"), t("frameInfoAwaiting")]);
    expect(frameDetailTitle(localWorkerFrame, net, "remote")).toContain(t("frameInfoAwaiting"));
    const html = renderToStaticMarkup(createElement(FrameDetails, {
      frame: localWorkerFrame, net, ownerId: "remote", pinned: true,
    }));
    expect(html).toContain(t("frameInfoAwaiting"));
  });
  it("only shows delivery for a known non-owner DONE producer", () => {
    expect(frameDelivery(frame({ node_id: "self", delivered: 1 }), net)).toBeNull();
    expect(frameDelivery(frame({ node_id: "remote", status: "RENDERING", delivered: 0 }), net)).toBeNull();
    expect(frameDelivery(frame({ node_id: "remote", delivered: 1 }), null)).toBeNull();
    expect(frameDelivery(frame(), net)).toBeNull();
  });
});

describe("metadata and preview selection", () => {
  const frames = [frame({ frame: 0 }), frame({ frame: 1 }), frame({ frame: 2, status: "RENDERING" }),
    frame({ frame: 3, status: "PENDING" }), frame({ frame: 4, status: "FAILED" })];
  it("prefers a DONE hover over a DONE pin, including frame zero", () => {
    expect(previewFrame(frames, 0, 1)).toBe(0);
  });
  it("keeps a DONE pin for all other hovered statuses", () => {
    for (const hover of [2, 3, 4]) expect(previewFrame(frames, hover, 1)).toBe(1);
  });
  it("returns to live preview when neither selection is DONE or after frame reset", () => {
    expect(previewFrame(frames, 2, 3)).toBeNull();
    expect(previewFrame(frames, null, null)).toBeNull();
    expect(previewFrame([], 0, 1)).toBeNull();
    expect(previewFrame([{ ...frames[0], status: "PENDING" }], null, 0)).toBeNull();
  });
  it("renders selectable buttons and accessible status titles for every status", () => {
    const html = renderToStaticMarkup(createElement(FrameMap, {
      frames, frameStart: 0, frameEnd: 4, selectedFrame: 3, onPickFrame: () => {},
      frameTitle: (number) => frameDetailTitle(frames[number], net),
    }));
    expect(html.match(/type="button"/g)).toHaveLength(5);
    expect(html).toContain('aria-pressed="true"');
    for (const text of ["done", "rendering", "queued", "error"]) expect(html).toContain(text);
  });
  it("does not attach one frame's metadata to an aggregate range", () => {
    const html = renderToStaticMarkup(createElement(FrameMap, {
      frames: [], frameStart: 1, frameEnd: 1000,
      frameTitle: () => "DO_NOT_USE_SINGLE_FRAME_DETAILS_FOR_RANGE",
    }));
    expect(html).toContain("frames 1–3");
    expect(html).not.toContain("DO_NOT_USE_SINGLE_FRAME_DETAILS_FOR_RANGE");
  });
  it("does not show old attempt times or producer after a reset", () => {
    const reset = frame({ status: "PENDING", started_at: 100, finished_at: 200, node_id: "self", generation: 1 });
    expect(frameRows(reset, net).map(([, value]) => value)).toEqual(["—", "—", "—", "—"]);
    const running = { ...reset, status: "RENDERING", started_at: 300 };
    expect(frameRows(running, net, "self", 310).find(([label]) => label === t("frameInfoFinished"))?.[1]).toBe("—");
  });
  it("keeps unknown values as dashes instead of estimates", () => {
    expect(frameRows(frame({ status: "PENDING" }), net).map(([, value]) => value)).toEqual(["—", "—", "—", "—"]);
    const html = renderToStaticMarkup(createElement(FrameDetails, { frame: null, net, pinned: false }));
    expect(html).toContain(t("frameInfoHint"));
    expect(html).not.toContain("Studio");
  });
});
