import { describe, expect, it } from "vitest";
import { canRetry, isEditLocked, isJobForeign, lockReason, trashAction, partitionFinished } from "./gates";
import type { Job, JobStatus } from "../../types";

const mk = (status: JobStatus, owner: string | null = null) =>
  ({ status, owner_id: owner } as unknown as Job);

// Фабрика для создания Job с любыми переопределениями
const j = (p: Partial<Job>): Job => ({
  id: "test-id",
  blend_path: "test.blend",
  scene: "Scene",
  frame_start: 1,
  frame_end: 10,
  blender_id: null,
  output_override: null,
  sort_order: 0,
  status: "QUEUED" as JobStatus,
  error: null,
  created_at: 0,
  frames_total: 10,
  frames_done: 0,
  frames_failed: 0,
  current_frame: null,
  engine: null,
  file_format: null,
  scenes: [],
  avg_frame_seconds: null,
  render_started_at: null,
  last_output_file: null,
  output_path: null,
  owner_id: null,
  local_phase: null,
  frames_awaiting_delivery: 0,
  warnings: [],
  enabled: true,
  extra_args: null,
  approved: false,
  view_layer: null,
  camera: null,
  collections_json: null,
  bundle_id: null,
  output_resolved: null, force_network: false,
  ...p,
} as Job);

describe("isJobForeign", () => {
  it("job without owner is own (legacy rows)", () => {
    expect(isJobForeign(mk("QUEUED", null), "me")).toBe(false);
  });
  it("own owner id is own", () => {
    expect(isJobForeign(mk("QUEUED", "me"), "me")).toBe(false);
  });
  it("other owner id is foreign", () => {
    expect(isJobForeign(mk("QUEUED", "other"), "me")).toBe(true);
  });
  it("unknown self id does not make own jobs foreign", () => {
    expect(isJobForeign(mk("QUEUED", null), null)).toBe(false);
  });
});

describe("isEditLocked", () => {
  it("foreign job is always locked", () => {
    expect(isEditLocked(mk("QUEUED", "other"), true)).toBe(true);
  });
  it("rendering and analyzing are locked", () => {
    expect(isEditLocked(mk("RENDERING"), false)).toBe(true);
    expect(isEditLocked(mk("ANALYZING"), false)).toBe(true);
  });
  it("queued, error, canceled and done are editable", () => {
    for (const st of ["QUEUED", "ERROR", "CANCELED", "DONE"] as JobStatus[]) {
      expect(isEditLocked(mk(st), false)).toBe(false);
    }
  });
});

describe("canRetry", () => {
  it("only error and canceled", () => {
    expect(canRetry(mk("ERROR"))).toBe(true);
    expect(canRetry(mk("CANCELED"))).toBe(true);
  });
  it("not for queued, rendering, analyzing, done", () => {
    for (const st of ["QUEUED", "RENDERING", "ANALYZING", "DONE"] as JobStatus[]) {
      expect(canRetry(mk(st))).toBe(false);
    }
  });
});

describe("lockReason", () => {
  it("names the reason so the panel can explain the lock", () => {
    expect(lockReason(mk("RENDERING"), false)).toBe("rendering");
    expect(lockReason(mk("ANALYZING"), false)).toBe("analyzing");
    expect(lockReason(mk("QUEUED", "other"), true)).toBe("foreign");
    expect(lockReason(mk("QUEUED"), false)).toBeNull();
  });
});

describe("trashAction", () => {
  it("чужая DONE — hide", () =>
    expect(trashAction(j({ owner_id: "z", status: "DONE" }), "me")).toBe("hide"));
  it("чужая не-DONE — delete (старая логика, глобально)", () =>
    expect(trashAction(j({ owner_id: "z", status: "ERROR" }), "me")).toBe("delete"));
  it("своя DONE — delete", () =>
    expect(trashAction(j({ owner_id: "me", status: "DONE" }), "me")).toBe("delete"));
  it("owner_id=null (легаси) — delete", () =>
    expect(trashAction(j({ owner_id: null, status: "DONE" }), "me")).toBe("delete"));
});

describe("partitionFinished", () => {
  it("свои → toDelete; чужие DONE → toHide; чужие ERROR/CANCELED не трогаем", () => {
    const list = [
      j({ id: "a", owner_id: "me", status: "DONE" }),
      j({ id: "b", owner_id: "z", status: "DONE" }),
      j({ id: "c", owner_id: "z", status: "ERROR" }),
      j({ id: "d", owner_id: null, status: "CANCELED" }),
    ];
    const { toDelete, toHide } = partitionFinished(list, "me");
    expect(toDelete.map((x) => x.id)).toEqual(["a", "d"]);
    expect(toHide.map((x) => x.id)).toEqual(["b"]);
  });
});
