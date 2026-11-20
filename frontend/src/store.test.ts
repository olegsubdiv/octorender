import { describe, expect, it } from "vitest";
import { applyEvent, emptyState } from "./store";
import type { Job, Peer } from "./types";

const job = (over: Partial<Job> = {}): Job => ({
  id: "j1", blend_path: "C:/x/s.blend", scene: "Scene",
  frame_start: 1, frame_end: 10, blender_id: null, output_override: null,
  sort_order: 0, status: "QUEUED", error: null, created_at: 1,
  frames_total: 10, frames_done: 0, frames_failed: 0, current_frame: null,
  engine: null, file_format: null, scenes: [], avg_frame_seconds: null,
  render_started_at: null, last_output_file: null, output_path: null,
  owner_id: null, local_phase: null, frames_awaiting_delivery: 0, warnings: [],
  enabled: true, approved: true, extra_args: null,
  view_layer: null, camera: null, collections_json: null, bundle_id: null,
  output_resolved: null, force_network: false, ...over,
});

const peer = (over: Partial<Peer> = {}): Peer => ({
  node_id: "x", name: "Peer-PC", address: "192.168.1.10",
  api_port: 8000, last_seen: 1, online: true,
  ...over,
});

describe("applyEvent", () => {
  it("updates event and reconnect state preserve update notifications", () => {
    const updates = {status: "available", current_version: "0.9.8-beta", checked_at: 1,
      install_supported: true, error: null,
      release: {version: "0.9.9-beta", release_url: "https://github.com/olegsubdiv/octorender/releases/tag/v0.9.9-beta", published_at: null, notes: "Changes"}} as const;
    const s = applyEvent(emptyState, {type: "updates", updates});
    expect(s.updates?.release?.version).toBe("0.9.9-beta");
    const reconnected = applyEvent(s, {type: "state", render_on: false, jobs: [], node: {name: "PC"},
      blenders: [], settings: {}, peers: [], updates});
    expect(reconnected.updates).toEqual(updates);
  });
  it("state event replaces everything", () => {
    const s = applyEvent(emptyState, {
      type: "state", render_on: true, jobs: [job()],
      node: { name: "PC" }, blenders: [], settings: {},
    } as never);
    expect(s.renderOn).toBe(true);
    expect(s.jobs).toHaveLength(1);
  });

  it("state event initializes peers", () => {
    const s = applyEvent(emptyState, {
      type: "state", render_on: false, jobs: [],
      node: { name: "PC" }, blenders: [], settings: {}, peers: [peer()],
    } as never);
    expect(s.peers).toHaveLength(1);
    expect(s.peers[0].node_id).toBe("x");
  });

  it("peers event replaces the array", () => {
    let s = applyEvent(emptyState, {
      type: "state", render_on: false, jobs: [],
      node: { name: "PC" }, blenders: [], settings: {}, peers: [peer()],
    } as never);
    s = applyEvent(s, { type: "peers", peers: [peer({ node_id: "y", name: "Other" })] } as never);
    expect(s.peers).toHaveLength(1);
    expect(s.peers[0].node_id).toBe("y");
  });

  it("job_update inserts new and replaces existing", () => {
    let s = applyEvent(emptyState, { type: "job_update", job: job() } as never);
    s = applyEvent(s, { type: "job_update", job: job({ status: "RENDERING" }) } as never);
    expect(s.jobs).toHaveLength(1);
    expect(s.jobs[0].status).toBe("RENDERING");
  });

  it("job_deleted removes", () => {
    let s = applyEvent(emptyState, { type: "job_update", job: job() } as never);
    s = applyEvent(s, { type: "job_deleted", job_id: "j1" } as never);
    expect(s.jobs).toHaveLength(0);
  });

  it("job_hidden removes like job_deleted", () => {
    let s = applyEvent(emptyState, { type: "job_update", job: job() } as never);
    s = applyEvent(s, { type: "job_hidden", job_id: "j1" } as never);
    expect(s.jobs).toHaveLength(0);
  });

  it("maps render_on from the state event", () => {
    const s = applyEvent(emptyState, {
      type: "state", render_on: true, jobs: [],
      node: { name: "PC" }, blenders: [], settings: {}, peers: [],
    } as never);
    expect(s.renderOn).toBe(true);
  });

  it("queue_update and node update fields", () => {
    let s = applyEvent(emptyState, { type: "queue_update", running: true } as never);
    s = applyEvent(s, { type: "node", node: { name: "PC" } } as never);
    expect(s.renderOn).toBe(true);
    expect(s.node?.name).toBe("PC");
  });
});
