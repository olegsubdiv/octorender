import { describe, expect, it } from "vitest";
import { buildSegments, FRAME_MAP_MAX_CELLS, displayedFrame, isPickable } from "./frame-map";
import type { FrameInfo } from "../../types";

const mk = (n: number, status = "PENDING"): FrameInfo[] =>
  Array.from({ length: n }, (_, i) => ({
    frame: i + 1, status, output_file: null,
  }));

describe("buildSegments", () => {
  it("below threshold: one segment per frame", () => {
    const segs = buildSegments(mk(90), 1, 90, FRAME_MAP_MAX_CELLS);
    expect(segs).toHaveLength(90);
    expect(segs[0].from).toBe(1);
    expect(segs[0].to).toBe(1);
    expect(segs[89].from).toBe(90);
  });

  it("above threshold: aggregates into at most maxCells segments", () => {
    const segs = buildSegments(mk(1000), 1, 1000, 400);
    // ровно maxCells, а не <=: иначе тест пропустил бы вырожденную
    // реализацию «весь диапазон одним сегментом» — она тоже даёт <= 400,
    // правильные from/to по краям и верную сумму counts (находка ревью)
    expect(segs.length).toBe(400);
    expect(segs[0].from).toBe(1);
    expect(segs[segs.length - 1].to).toBe(1000);
    // сегменты контигуальны: без дыр и перекрытий
    for (let i = 1; i < segs.length; i++) {
      expect(segs[i].from).toBe(segs[i - 1].to + 1);
    }
  });

  it("aggregated segment counts every status it covers", () => {
    const frames = mk(1000);
    for (let i = 0; i < 10; i++) frames[i].status = "DONE";
    const segs = buildSegments(frames, 1, 1000, 400);
    const total = segs.reduce(
      (n, s) => n + Object.values(s.counts).reduce((a, b) => a + b, 0), 0);
    expect(total).toBe(1000);
    expect(segs[0].counts.DONE).toBeGreaterThan(0);
  });

  it("dominant status wins the segment colour key", () => {
    const frames = mk(1000, "DONE");
    frames[999].status = "FAILED";
    const segs = buildSegments(frames, 1, 1000, 400);
    expect(segs[0].dominant).toBe("DONE");
  });

  it("missing frame rows count as PENDING", () => {
    // строки кадров могут ещё не существовать — диапазон задачи главнее
    const segs = buildSegments([], 1, 50, FRAME_MAP_MAX_CELLS);
    expect(segs).toHaveLength(50);
    expect(segs[0].dominant).toBe("PENDING");
  });

  it("empty range yields no segments", () => {
    expect(buildSegments([], 5, 4, FRAME_MAP_MAX_CELLS)).toEqual([]);
  });
});

describe("displayedFrame", () => {
  it("hover важнее фиксации", () => expect(displayedFrame(7, 3, 10)).toBe(7));
  it("фиксация важнее живого", () => expect(displayedFrame(null, 3, 10)).toBe(3));
  it("живой режим — последний готовый", () => expect(displayedFrame(null, null, 10)).toBe(10));
  it("нет готовых — null", () => expect(displayedFrame(null, null, 0)).toBeNull());
  it("кадр 0 валиден для hover", () => expect(displayedFrame(0, 3, 10)).toBe(0));
  it("кадр 0 валиден для фиксации", () => expect(displayedFrame(null, 0, 10)).toBe(0));
});

describe("isPickable", () => {
  const seg = (from: number, to: number, dominant: string) =>
    ({ from, to, counts: { [dominant]: to - from + 1 }, dominant });
  it("одиночный DONE — да", () => expect(isPickable(seg(5, 5, "DONE"))).toBe(true));
  it("одиночный PENDING/FAILED — нет", () => {
    expect(isPickable(seg(5, 5, "PENDING"))).toBe(false);
    expect(isPickable(seg(5, 5, "FAILED"))).toBe(false);
  });
  it("агрегированный сегмент — нет, даже DONE", () =>
    expect(isPickable(seg(1, 4, "DONE"))).toBe(false));
});
