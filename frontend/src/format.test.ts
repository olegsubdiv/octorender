import { describe, expect, it } from "vitest";
import { basename, etaSeconds, formatClock, formatDateTime, formatDuration, formatDurationShort, isFileDrag, isNearBottom, jobFinishedAt, progressPct, queueEtaSeconds, renderStatusKey, reorderSortValue, scrubFrame, sortOrderBetween, sortedJobs, spreadBetween, splitFinished } from "./format";
import type { Job } from "./types";

const legacyJob = (done: number, total: number, status = "RENDERING") =>
  ({ frames_done: done, frames_total: total, status }) as never;

describe("format", () => {
  it("progressPct", () => {
    expect(progressPct(legacyJob(0, 100))).toBe(0);
    expect(progressPct(legacyJob(72, 100))).toBe(72);
    expect(progressPct(legacyJob(0, 0, "DONE"))).toBe(100);
    expect(progressPct(legacyJob(1, 3))).toBe(33);
  });
  it("basename handles windows paths", () => {
    expect(basename("C:\\proj\\shots\\hero_v04.blend")).toBe("hero_v04.blend");
    expect(basename("C:/proj/hero.blend")).toBe("hero.blend");
  });
});

const job = (over: Partial<Job>): Job => ({
  id: "1", blend_path: "x.blend", scene: "S", frame_start: 1, frame_end: 10,
  blender_id: null, output_override: null, sort_order: 1, status: "RENDERING",
  error: null, created_at: 0, frames_total: 10, frames_done: 4, frames_failed: 0,
  current_frame: null, engine: null, file_format: null, scenes: [],
  avg_frame_seconds: null, render_started_at: null, last_output_file: null,
  output_path: null, owner_id: null, local_phase: null, frames_awaiting_delivery: 0,
  warnings: [], enabled: true, approved: true, extra_args: null,
  view_layer: null, camera: null, collections_json: null, bundle_id: null,
  output_resolved: null, force_network: false, ...over,
});

describe("formatDuration", () => {
  it("seconds", () => expect(formatDuration(42)).toBe("42 с"));
  it("minutes", () => expect(formatDuration(192)).toBe("3 мин 12 с"));
  it("hours", () => expect(formatDuration(7500)).toBe("2 ч 05 мин"));
});

describe("formatDurationShort", () => {
  it("seconds", () => expect(formatDurationShort(42)).toBe("42 с"));
  it("minutes rounded", () => expect(formatDurationShort(192)).toBe("3 мин"));
  it("hours", () => expect(formatDurationShort(4980)).toBe("1 ч 23 мин"));
});

describe("formatClock", () => {
  it("pads seconds", () => expect(formatClock(5)).toBe("0:05"));
  it("minutes", () => expect(formatClock(71)).toBe("1:11"));
});

describe("etaSeconds", () => {
  it("null without avg", () => expect(etaSeconds(job({}))).toBeNull());
  it("remaining × avg", () =>
    expect(etaSeconds(job({ avg_frame_seconds: 10 }))).toBe(60));
});

describe("sortOrderBetween", () => {
  it("empty list", () => expect(sortOrderBetween(undefined, undefined)).toBe(1));
  it("to top", () => expect(sortOrderBetween(undefined, 5)).toBe(4));
  it("to bottom", () => expect(sortOrderBetween(7, undefined)).toBe(8));
  it("between", () => expect(sortOrderBetween(1, 2)).toBe(1.5));
});

describe("spreadBetween", () => {
  it("n=0 -> пустой массив", () => expect(spreadBetween(1, 2, 0)).toEqual([]));
  it("n=1 совпадает с sortOrderBetween", () => {
    expect(spreadBetween(1, 2, 1)).toEqual([sortOrderBetween(1, 2)]);
    expect(spreadBetween(undefined, 5, 1)).toEqual([sortOrderBetween(undefined, 5)]);
    expect(spreadBetween(7, undefined, 1)).toEqual([sortOrderBetween(7, undefined)]);
    expect(spreadBetween(undefined, undefined, 1)).toEqual([sortOrderBetween(undefined, undefined)]);
  });
  it("между двумя границами — n возрастающих значений строго внутри интервала", () => {
    const values = spreadBetween(0, 8, 3);
    expect(values).toEqual([2, 4, 6]);
    expect(values.every((v) => v > 0 && v < 8)).toBe(true);
  });
  it("нет левой границы — n значений перед next", () => {
    expect(spreadBetween(undefined, 10, 3)).toEqual([7, 8, 9]);
  });
  it("нет правой границы — n значений после prev", () => {
    expect(spreadBetween(5, undefined, 3)).toEqual([6, 7, 8]);
  });
  it("нет обеих границ — 1..n", () => {
    expect(spreadBetween(undefined, undefined, 3)).toEqual([1, 2, 3]);
  });
});

describe("sortedJobs", () => {
  it("orders by sort_order", () => {
    const list = [job({ id: "b", sort_order: 2 }), job({ id: "a", sort_order: 1 })];
    expect(sortedJobs(list).map((j) => j.id)).toEqual(["a", "b"]);
  });
});

describe("isFileDrag", () => {
  it("true when Files present", () => expect(isFileDrag(["Files"])).toBe(true));
  it("false for other types", () => expect(isFileDrag(["text/plain"])).toBe(false));
  it("false for empty", () => expect(isFileDrag([])).toBe(false));
});

describe("reorderSortValue", () => {
  const list = [
    { id: "a", sort_order: 1 }, { id: "b", sort_order: 2 },
    { id: "c", sort_order: 3 }, { id: "d", sort_order: 4 },
  ];
  it("move down: a -> index 2 lands between c and d", () =>
    expect(reorderSortValue(list, "a", 2, false, null)).toBe(3.5));
  it("move up: d -> index 1 lands between a and b", () =>
    expect(reorderSortValue(list, "d", 1, false, null)).toBe(1.5));
  it("to top: index 0 stays above b", () =>
    expect(reorderSortValue(list, "a", 0, false, null)).toBe(1));
  it("to bottom: index 3 goes past d", () =>
    expect(reorderSortValue(list, "a", 3, false, null)).toBe(5));
  it("overActive puts it just before the active job", () =>
    expect(reorderSortValue(list, "c", 0, true, 10)).toBe(9));
  it("overActive without an active job falls back to normal insert", () =>
    expect(reorderSortValue(list, "c", 0, true, null)).toBe(0));
});

describe("splitFinished", () => {
  it("пустой список", () =>
    expect(splitFinished([])).toEqual({ pending: [], finished: [] }));
  it("DONE/ERROR/CANCELED уходят в finished, порядок сохраняется", () => {
    const list = [
      job({ id: "d", status: "DONE" }),
      job({ id: "q", status: "QUEUED" }),
      job({ id: "e", status: "ERROR" }),
      job({ id: "r", status: "RENDERING" }),
      job({ id: "c", status: "CANCELED" }),
    ];
    const { pending, finished } = splitFinished(list);
    expect(pending.map((j) => j.id)).toEqual(["q", "r"]);
    expect(finished.map((j) => j.id)).toEqual(["d", "e", "c"]);
  });
  it("активная задача не финишная даже со статусом ERROR", () => {
    // хвост рендера/доставки ещё крутится — карточка должна остаться в очереди
    const active = job({ id: "a", status: "ERROR", current_frame: 5 });
    const preparing = job({ id: "p", status: "ERROR", local_phase: "prepare" });
    expect(splitFinished([active, preparing]).finished).toEqual([]);
  });
});

describe("scrubFrame", () => {
  it("10 равномерных кадров 1..90 — как в спеке §2", () => {
    const frames = Array.from({ length: 10 }, (_, i) => scrubFrame(1, 90, i));
    expect(frames).toEqual([1, 11, 21, 31, 41, 50, 60, 70, 80, 90]);
  });
  it("края диапазона точны при смещённом старте", () => {
    expect(scrubFrame(100, 190, 0)).toBe(100);
    expect(scrubFrame(100, 190, 9)).toBe(190);
  });
});

describe("renderStatusKey", () => {
  it("выключен — при любом active", () => {
    expect(renderStatusKey(false, false)).toBe("renderOffSub");
    expect(renderStatusKey(false, true)).toBe("renderOffSub");
  });
  it("включен + активная задача = идёт", () =>
    expect(renderStatusKey(true, true)).toBe("renderGoing"));
  it("включен + нет активного кадра = ожидание или завершение", () => {
    expect(renderStatusKey(true, false, true)).toBe("renderWaiting");
    expect(renderStatusKey(true, false, false)).toBe("renderFinished");
  });
});

describe("queueEtaSeconds", () => {
  it("null без данных", () =>
    expect(queueEtaSeconds([job({})])).toBeNull());
  it("сумма по незавершённым с avg", () =>
    expect(queueEtaSeconds([
      job({ avg_frame_seconds: 10 }),                      // (10-4)*10 = 60
      job({ id: "2", avg_frame_seconds: 5, frames_done: 0 }), // 10*5 = 50
    ])).toBe(110));
  it("DONE/ERROR/CANCELED и выключенные не считаются", () =>
    expect(queueEtaSeconds([
      job({ status: "DONE", avg_frame_seconds: 10 }),
      job({ id: "2", status: "ERROR", avg_frame_seconds: 10 }),
      job({ id: "3", enabled: false, avg_frame_seconds: 10 }),
    ])).toBeNull());
  it("нулевой остаток — null", () =>
    expect(queueEtaSeconds([
      job({ avg_frame_seconds: 10, frames_done: 10 }),
    ])).toBeNull());
});

describe("isNearBottom", () => {
  it("у дна", () => expect(isNearBottom(880, 120, 1000)).toBe(true));
  it("в пределах slack", () => expect(isNearBottom(870, 120, 1000)).toBe(true));
  it("выше slack", () => expect(isNearBottom(500, 120, 1000)).toBe(false));
  it("контент короче окна", () => expect(isNearBottom(0, 200, 100)).toBe(true));
});

describe("formatDateTime", () => {
  it("формат дд.мм чч:мм", () =>
    // локальная таймзона машины — проверяем форму, не конкретные цифры
    expect(formatDateTime(1_753_000_000)).toMatch(/^\d{2}\.\d{2} \d{2}:\d{2}$/));
});

describe("jobFinishedAt", () => {
  const f = (frame: number, status: string, finished_at: number | null) =>
    ({ frame, status, output_file: null, finished_at }) as never;
  it("максимум по DONE-кадрам", () =>
    expect(jobFinishedAt([f(1, "DONE", 100), f(2, "DONE", 250), f(3, "DONE", 200)])).toBe(250));
  it("PENDING/FAILED не считаются", () =>
    expect(jobFinishedAt([f(1, "PENDING", 999), f(2, "FAILED", 500)])).toBeNull());
  it("DONE без finished_at (легаси) — не падает", () =>
    expect(jobFinishedAt([f(1, "DONE", null)])).toBeNull());
});
