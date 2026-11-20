import { describe, expect, it } from "vitest";
import { bundleMembers, bundleIndex, bundleMemberLabel, buildBundleDiff } from "./bundle";
import type { Job } from "../../types";
import type { FormValues } from "./use-job-form";

const mkJob = (over: Partial<Job> = {}): Job => ({
  id: "j1", blend_path: "C:/x/test.blend", scene: "Scene",
  frame_start: 1, frame_end: 90, blender_id: null, output_override: null,
  sort_order: 0, status: "QUEUED", error: null,
  created_at: 1000, frames_total: 90, frames_done: 0,
  frames_failed: 0, current_frame: null,
  engine: null, file_format: null, scenes: [], avg_frame_seconds: null,
  render_started_at: null, last_output_file: null, output_path: null,
  owner_id: null, local_phase: null, frames_awaiting_delivery: 0,
  warnings: [], enabled: true, extra_args: null, approved: true,
  view_layer: null, camera: null, collections_json: null,
  bundle_id: null, output_resolved: null, force_network: false,
  ...over,
} as Job);

describe("bundleMembers", () => {
  it("задача вне связки -> [job]", () => {
    const job = mkJob({ id: "j1", bundle_id: null });
    expect(bundleMembers([job], job)).toEqual([job]);
  });

  it("собирает живых участников по bundle_id и сортирует по created_at", () => {
    const job = mkJob({ id: "j2", bundle_id: "b1", created_at: 200 });
    const j1 = mkJob({ id: "j1", bundle_id: "b1", created_at: 100 });
    const j3 = mkJob({ id: "j3", bundle_id: "b1", created_at: 300 });
    const other = mkJob({ id: "other", bundle_id: "b2", created_at: 50 });
    const members = bundleMembers([j1, job, j3, other], job);
    expect(members.map((m) => m.id)).toEqual(["j1", "j2", "j3"]);
  });

  it("равные created_at -> tie-break по id", () => {
    const x = mkJob({ id: "x", bundle_id: "bundle", created_at: 100 });
    const y = mkJob({ id: "y", bundle_id: "bundle", created_at: 100 });
    // порядок во входном списке нарочно обратный алфавитному
    const members = bundleMembers([y, x], x);
    expect(members.map((m) => m.id)).toEqual(["x", "y"]);
  });

  it("job передаётся явно даже если в jobs его версия устарела/отсутствует", () => {
    const job = mkJob({ id: "j1", bundle_id: "b1", created_at: 100 });
    const stale: Job[] = []; // список стора ещё не содержит job
    expect(bundleMembers(stale, job)).toEqual([job]);
  });
});

describe("bundleIndex", () => {
  it("нумерация k/n в списке из трёх", () => {
    const j1 = mkJob({ id: "j1" });
    const j2 = mkJob({ id: "j2" });
    const j3 = mkJob({ id: "j3" });
    expect(bundleIndex(j2, [j1, j2, j3])).toEqual({ k: 2, n: 3 });
  });

  it("после удаления среднего из связки — перенумерация оставшихся", () => {
    const j1 = mkJob({ id: "j1" });
    const j3 = mkJob({ id: "j3" });
    // j2 удалена — список живых участников передаётся уже без неё
    expect(bundleIndex(j3, [j1, j3])).toEqual({ k: 2, n: 2 });
  });

  it("задача вне связки -> {k:1, n:1}", () => {
    const job = mkJob({ id: "solo", bundle_id: null });
    expect(bundleIndex(job, bundleMembers([], job))).toEqual({ k: 1, n: 1 });
  });
});

describe("bundleMemberLabel", () => {
  it("оба поля заданы -> 'слой · камера'", () => {
    const m = mkJob({ view_layer: "ViewLayer", camera: "Camera" });
    expect(bundleMemberLabel(m, "как в файле")).toBe("ViewLayer · Camera");
  });

  it("оба поля null -> подстановка asInFile для каждого", () => {
    const m = mkJob({ view_layer: null, camera: null });
    expect(bundleMemberLabel(m, "как в файле")).toBe("как в файле · как в файле");
  });

  it("частично заполнено — подставляется только для null-поля", () => {
    const m = mkJob({ view_layer: "ViewLayer", camera: null });
    expect(bundleMemberLabel(m, "как в файле")).toBe("ViewLayer · как в файле");
  });
});

describe("buildBundleDiff", () => {
  const job = mkJob({
    scene: "Scene", frame_start: 1, frame_end: 90,
    blender_id: null, output_override: null, extra_args: null,
  });
  const clean: FormValues = {
    scene: "Scene", frameStart: 1, frameEnd: 90,
    blenderId: "", output: "", extraArgs: "",
  };

  it("без изменений -> пустой патч", () => {
    expect(buildBundleDiff(job, clean)).toEqual({});
  });

  it("изменённый диапазон попадает в патч", () => {
    expect(buildBundleDiff(job, { ...clean, frameEnd: 120 })).toEqual({ frame_end: 120 });
  });

  it("сцена никогда не попадает в патч, даже если изменена", () => {
    const diff = buildBundleDiff(job, { ...clean, scene: "Scene.001" });
    expect(diff).toEqual({});
    expect(diff).not.toHaveProperty("scene");
  });

  it("несколько изменённых полей одновременно", () => {
    const diff = buildBundleDiff(job, {
      ...clean, blenderId: "b2", extraArgs: "--threads 8",
    });
    expect(diff).toEqual({ blender_id: "b2", extra_args: "--threads 8" });
  });

  it("пустая строка вывода -> не считается изменением относительно null", () => {
    expect(buildBundleDiff(job, { ...clean, output: "" })).toEqual({});
  });
});
