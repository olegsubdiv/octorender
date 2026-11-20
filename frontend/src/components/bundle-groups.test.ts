import { describe, expect, it } from "vitest";
import { groupByAdjacency, resolveDropBounds } from "./bundle-groups";
import type { Job } from "../types";

// Вход уже отсортирован по sort_order — как рендерится очередь (SortableJobList
// применяет sortedJobs ДО группировки). mkJob — минимальный Job-фикстур, как в
// job-window/bundle.test.ts.
const mkJob = (over: Partial<Job> = {}): Job => ({
  id: "j", blend_path: "C:/x/test.blend", scene: "Scene",
  frame_start: 1, frame_end: 90, blender_id: null, output_override: null,
  sort_order: 0, status: "QUEUED", error: null,
  created_at: 1000, frames_total: 90, frames_done: 0,
  frames_failed: 0, current_frame: null,
  engine: null, file_format: null, scenes: [], avg_frame_seconds: null,
  render_started_at: null, last_output_file: null, output_path: null,
  owner_id: null, local_phase: null, frames_awaiting_delivery: 0,
  warnings: [], enabled: true, extra_args: null, approved: true,
  view_layer: null, camera: null, collections_json: null,
  bundle_id: null, output_resolved: null,
  ...over,
} as Job);

describe("groupByAdjacency", () => {
  it("пустой список -> пустой массив групп", () => {
    expect(groupByAdjacency([])).toEqual([]);
  });

  it("смежные клоны одной связки группируются", () => {
    const a = mkJob({ id: "a", bundle_id: "b1" });
    const b = mkJob({ id: "b", bundle_id: "b1" });
    const c = mkJob({ id: "c", bundle_id: "b1" });
    expect(groupByAdjacency([a, b, c])).toEqual([
      { bundleId: "b1", jobs: [a, b, c] },
    ]);
  });

  it("задачи без bundle_id — каждая своя группа с bundleId null", () => {
    const a = mkJob({ id: "a", bundle_id: null });
    const b = mkJob({ id: "b", bundle_id: null });
    expect(groupByAdjacency([a, b])).toEqual([
      { bundleId: null, jobs: [a] },
      { bundleId: null, jobs: [b] },
    ]);
  });

  it("вклинившаяся сторонняя задача рвёт связку: смежная пара после разрыва — группа, одиночный остаток — нет", () => {
    // связка b1: a,b,c,d; между b и c вклинилась чужая x
    const a = mkJob({ id: "a", bundle_id: "b1" });
    const b = mkJob({ id: "b", bundle_id: "b1" });
    const x = mkJob({ id: "x", bundle_id: null });
    const c = mkJob({ id: "c", bundle_id: "b1" });
    const d = mkJob({ id: "d", bundle_id: "b1" });
    expect(groupByAdjacency([a, b, x, c, d])).toEqual([
      { bundleId: "b1", jobs: [a, b] },   // смежная пара до разрыва — группа
      { bundleId: null, jobs: [x] },       // сторонняя — одиночка
      { bundleId: "b1", jobs: [c, d] },    // смежная пара ПОСЛЕ разрыва — тоже группа
    ]);
  });

  it("одиночная задача со bundle_id, чей сосед не из связки -> не группа (bundleId null)", () => {
    const a = mkJob({ id: "a", bundle_id: "b1" });
    const x = mkJob({ id: "x", bundle_id: null });
    const c = mkJob({ id: "c", bundle_id: "b1" });
    expect(groupByAdjacency([a, x, c])).toEqual([
      { bundleId: null, jobs: [a] },
      { bundleId: null, jobs: [x] },
      { bundleId: null, jobs: [c] },
    ]);
  });

  it("два разных bundle_id смежно — каждая своя группа", () => {
    const a = mkJob({ id: "a", bundle_id: "b1" });
    const b = mkJob({ id: "b", bundle_id: "b1" });
    const c = mkJob({ id: "c", bundle_id: "b2" });
    const d = mkJob({ id: "d", bundle_id: "b2" });
    expect(groupByAdjacency([a, b, c, d])).toEqual([
      { bundleId: "b1", jobs: [a, b] },
      { bundleId: "b2", jobs: [c, d] },
    ]);
  });

  it("пустая строка bundle_id трактуется как отсутствие связки", () => {
    const a = mkJob({ id: "a", bundle_id: "" as unknown as string });
    const b = mkJob({ id: "b", bundle_id: "" as unknown as string });
    expect(groupByAdjacency([a, b])).toEqual([
      { bundleId: null, jobs: [a] },
      { bundleId: null, jobs: [b] },
    ]);
  });
});

// Round 2 ревью (Critical): off-by-one при дропе связки ВНИЗ — resolveDropBounds
// выносит границы вставки (какие задачи станут новыми соседями) в чистую
// функцию, единую для sort_order (onGroupHeaderPointerUp) и для линии-
// индикатора (BundleDragGhost, через dropNeighborIndices) — призрак и коммит
// не могут разойтись, потому что оба считаются одной и той же арифметикой.
describe("resolveDropBounds", () => {
  // 2 связки по 2 задачи: [a,b]=g0, [c,d]=g1
  const a = mkJob({ id: "a", bundle_id: "g0" });
  const b = mkJob({ id: "b", bundle_id: "g0" });
  const c = mkJob({ id: "c", bundle_id: "g1" });
  const d = mkJob({ id: "d", bundle_id: "g1" });
  const groups2 = groupByAdjacency([a, b, c, d]);

  it("вниз на 2 связках — критический кейс (раньше давал тихий no-op)", () => {
    // тащим g0 (индекс 0) вниз ЗА g1 (to=1, последний валидный индекс)
    expect(resolveDropBounds(groups2, 0, 1)).toEqual({ prev: d, next: undefined });
  });

  // 3 одиночные группы (bundleId null, по одной задаче) — для остальных кейсов
  // связки как таковые не нужны, важна только позиционная арифметика
  const x = mkJob({ id: "x", bundle_id: null });
  const y = mkJob({ id: "y", bundle_id: null });
  const z = mkJob({ id: "z", bundle_id: null });
  const groups3 = groupByAdjacency([x, y, z]);

  it("вверх на одну позицию", () => {
    // тащим z (индекс 2) наверх, останавливаем перед y (to=1)
    expect(resolveDropBounds(groups3, 2, 1)).toEqual({ prev: x, next: y });
  });

  it("между тремя — вставка между вторым и третьим блоком", () => {
    // тащим x (индекс 0) вниз, останавливаем перед z (to=1)
    expect(resolveDropBounds(groups3, 0, 1)).toEqual({ prev: y, next: z });
  });

  it("в самое начало", () => {
    expect(resolveDropBounds(groups3, 2, 0)).toEqual({ prev: undefined, next: x });
  });

  it("на своё место (fromIndex===to) — исходные соседи, без изменений", () => {
    expect(resolveDropBounds(groups3, 1, 1)).toEqual({ prev: x, next: z });
  });
});
