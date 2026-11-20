import { t } from "../../strings";
import type { FrameInfo, NetContext } from "../../types";

export function validFrameTime(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value)
    && value >= 0 && Number.isFinite(new Date(value * 1000).getTime());
}

/** Seconds from the frame's own timestamps, never a job-wide average. */
export function frameDuration(frame: FrameInfo, now = Date.now() / 1000): number | null {
  if (frame.status === "PENDING" || !validFrameTime(frame.started_at)) return null;
  const end = frame.status === "RENDERING" ? now : frame.finished_at;
  if (!validFrameTime(end) || end < frame.started_at) return null;
  return end - frame.started_at;
}

export function frameNode(frame: FrameInfo, net: NetContext | null): string {
  if (frame.status === "PENDING" || !frame.node_id) return "—";
  if (net?.self?.node_id === frame.node_id) {
    return `${net.self.name} · ${t("thisPcSuffix")}`;
  }
  const peer = net?.peers.find((p) => p.node_id === frame.node_id);
  const name = peer?.name || frame.node_id.slice(0, 8);
  return peer?.online ? name : `${name} · ${t("workerOffline")}`;
}

/** Delivery is the owner's acknowledgement, not proof of a file on this PC. */
export function frameDelivery(
  frame: FrameInfo, net: NetContext | null, ownerId?: string | null,
): string | null {
  // A local producer still uploads frames for a foreign job. Conversely, frames
  // produced by the owner need no delivery, wherever their replicated row is read.
  const owner = ownerId ?? net?.self?.node_id;
  if (frame.status !== "DONE" || !frame.node_id || !owner
      || frame.node_id === owner) return null;
  if (frame.delivered === 1 || frame.delivered === true) return t("frameInfoDelivered");
  if (frame.delivered === 0 || frame.delivered === false) return t("frameInfoAwaiting");
  return "—";
}

export function frameTime(value: number | null | undefined): string {
  return validFrameTime(value) ? new Date(value * 1000).toLocaleString() : "—";
}

export function frameDurationLabel(frame: FrameInfo, now?: number): string {
  const seconds = frameDuration(frame, now);
  if (seconds == null) return "—";
  // Preserve seconds even for hour-long frames; compact job estimates round minutes.
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 3600)}:${String(Math.floor(whole / 60) % 60).padStart(2, "0")}:${String(whole % 60).padStart(2, "0")}`;
}

export function frameStatusLabel(status: string): string {
  const key: Record<string, string> = {
    DONE: "frameStatusDone", RENDERING: "frameStatusRendering",
    PENDING: "frameStatusPending", FAILED: "frameStatusFailed",
  };
  return key[status] ? t(key[status]) : status;
}

export function frameRows(
  frame: FrameInfo, net: NetContext | null, ownerId?: string | null, now?: number,
): [string, string][] {
  const rows: [string, string][] = [
    [t("frameInfoWorker"), frameNode(frame, net)],
    [t(frame.status === "RENDERING" ? "frameInfoElapsed" : "frameInfoDuration"), frameDurationLabel(frame, now)],
    // Resetting a frame for another attempt may retain the previous timestamps
    // in the database. Only expose times belonging to the current status.
    [t("frameInfoStarted"), frame.status === "PENDING" ? "—" : frameTime(frame.started_at)],
    [t("frameInfoFinished"), frame.status === "DONE" || frame.status === "FAILED" ? frameTime(frame.finished_at) : "—"],
  ];
  const delivery = frameDelivery(frame, net, ownerId);
  if (delivery != null) rows.push([t("frameInfoDelivery"), delivery]);
  return rows;
}

export function frameDetailTitle(frame: FrameInfo, net: NetContext | null, ownerId?: string | null): string {
  return [
    `${t("frameLabelSingle").replace("{n}", String(frame.frame))} · ${frameStatusLabel(frame.status)}`,
    ...frameRows(frame, net, ownerId).map(([label, value]) => `${label}: ${value}`),
  ].join("\n");
}

/** Metadata selection accepts every status; image selection accepts only DONE. */
export function previewFrame(frames: FrameInfo[], hover: number | null, pinned: number | null): number | null {
  const done = new Set(frames.filter((f) => f.status === "DONE").map((f) => f.frame));
  return hover != null && done.has(hover) ? hover
    : pinned != null && done.has(pinned) ? pinned : null;
}
