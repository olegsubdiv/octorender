import { describe, expect, it } from "vitest";
import { computeDirty, buildPatch, shouldResetForm, type FormValues } from "./use-job-form";
import type { Job } from "../../types";

const job = {
  id: "j1", scene: "Scene", frame_start: 1, frame_end: 90,
  blender_id: null, output_override: null, extra_args: null,
} as unknown as Job;

const clean: FormValues = {
  scene: "Scene", frameStart: 1, frameEnd: 90,
  blenderId: "", output: "", extraArgs: "",
};

describe("computeDirty", () => {
  it("clean form is not dirty", () => {
    expect(computeDirty(job, clean)).toBe(false);
  });

  it("changed range is dirty", () => {
    expect(computeDirty(job, { ...clean, frameEnd: 91 })).toBe(true);
  });

  it("changed extra args is dirty", () => {
    expect(computeDirty(job, { ...clean, extraArgs: "--threads 8" })).toBe(true);
  });

  it("null and empty string are the same value", () => {
    // output_override=null в задаче и "" в поле — не изменение
    expect(computeDirty(job, { ...clean, output: "" })).toBe(false);
  });
});

describe("buildPatch", () => {
  it("empty strings become null", () => {
    const p = buildPatch({ ...clean, output: "", extraArgs: "" });
    expect(p.output_override).toBeNull();
    expect(p.extra_args).toBeNull();
  });

  it("carries trimmed values", () => {
    const p = buildPatch({ ...clean, extraArgs: "  --threads 8  " });
    expect(p.extra_args).toBe("--threads 8");
  });
});

// Ревью B-Task 8 (round 2, Critical): «открыть →» в BundleSection меняет
// job-проп БЕЗ remount (нет key) — старый гейт useJobForm (сбрасывать форму
// только когда чистая) был расcчитан на WS-обновления ТОЙ ЖЕ задачи, но
// глотал и смену id: правки задачи A уезжали в PATCH задачи B. Таблица
// случаев ниже фиксирует контракт: смена id — БЕЗУСЛОВНЫЙ сброс, тот же id —
// прежний гейт !dirty.
describe("shouldResetForm", () => {
  it.each([
    // [prevId, nextId, dirty, expected, описание]
    ["j1", "j2", true, true, "смена id, форма грязная -> сброс (Critical-кейс заражения)"],
    ["j1", "j2", false, true, "смена id, форма чистая -> сброс"],
    ["j1", "j1", true, false, "тот же id, форма грязная -> НЕ сбрасывать (WS-апдейт не затирает правку)"],
    ["j1", "j1", false, true, "тот же id, форма чистая -> сброс (подхватить внешнее обновление)"],
    [null, "j1", true, true, "первый маунт (prevId ещё не задан), грязных данных быть не может, но и тут сброс"],
  ] as const)("prevId=%s nextId=%s dirty=%s -> %s (%s)", (prevId, nextId, dirty, expected, _desc) => {
    expect(shouldResetForm(prevId, nextId, dirty)).toBe(expected);
  });
});
