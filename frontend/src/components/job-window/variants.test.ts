import { describe, expect, it } from "vitest";
import { buildDefaultPicks, buildSelections, countNew } from "./variants";
import type { SceneInfo } from "../../types";

const scene = (over: Partial<SceneInfo> = {}): SceneInfo => ({
  name: "Scene", frame_start: 1, frame_end: 90, camera: "Camera",
  engine: "CYCLES", output_path: "//render/", file_format: "PNG",
  view_layers: [{ name: "ViewLayer", use: true }, { name: "Volumetrics", use: false }],
  cameras: ["Camera", "Camera_close"],
  collections: [{ name: "Props", render: true }],
  ...over,
});

// countNew принимает только поля, которые реально сравнивает — так тесты не
// обязаны собирать полный Job на каждую строчку
const bundleJob = (over: { scene: string; view_layer: string | null; camera: string | null }) => over;

describe("buildSelections", () => {
  it("пустой выбор -> []", () => {
    expect(buildSelections({})).toEqual([]);
  });

  it("выключенная сцена не даёт селекций, даже если чипы отмечены", () => {
    const picks = {
      Scene: { on: false, layers: { ViewLayer: true }, cameras: { Camera: true } },
    };
    expect(buildSelections(picks)).toEqual([]);
  });

  it("комбинаторика: слои × камеры внутри включённой сцены", () => {
    const picks = {
      Scene: {
        on: true,
        layers: { ViewLayer: true, Volumetrics: true },
        cameras: { Camera: true, Camera_close: true },
      },
    };
    const sels = buildSelections(picks);
    expect(sels).toHaveLength(4);
    expect(sels).toEqual(expect.arrayContaining([
      { scene: "Scene", view_layer: "ViewLayer", camera: "Camera" },
      { scene: "Scene", view_layer: "ViewLayer", camera: "Camera_close" },
      { scene: "Scene", view_layer: "Volumetrics", camera: "Camera" },
      { scene: "Scene", view_layer: "Volumetrics", camera: "Camera_close" },
    ]));
  });

  it("несколько сцен: комбинаторика не смешивается между сценами", () => {
    const picks = {
      Scene: { on: true, layers: { ViewLayer: true }, cameras: { Camera: true } },
      "Scene.001": { on: true, layers: { ViewLayer: true }, cameras: { Camera: true } },
    };
    const sels = buildSelections(picks);
    expect(sels).toEqual(expect.arrayContaining([
      { scene: "Scene", view_layer: "ViewLayer", camera: "Camera" },
      { scene: "Scene.001", view_layer: "ViewLayer", camera: "Camera" },
    ]));
    expect(sels).toHaveLength(2);
  });

  it("сцена включена, но ни один слой/камера не отмечены -> без селекций", () => {
    const picks = {
      Scene: { on: true, layers: { ViewLayer: false }, cameras: { Camera: false } },
    };
    expect(buildSelections(picks)).toEqual([]);
  });
});

describe("buildDefaultPicks", () => {
  it("активная сцена включена с её use-слоями и активной камерой; остальные выключены", () => {
    const scenes = [
      scene(),
      scene({ name: "Scene.001", camera: "Camera_close" }),
    ];
    const picks = buildDefaultPicks(scenes, "Scene");
    expect(picks.Scene.on).toBe(true);
    expect(picks.Scene.layers).toEqual({ ViewLayer: true, Volumetrics: false });
    expect(picks.Scene.cameras).toEqual({ Camera: true, Camera_close: false });
    expect(picks["Scene.001"].on).toBe(false);
    // предзаполнение сохраняется и для выключенной сцены — включить чекбокс
    // сцены сразу даёт осмысленный набор, а не пустоту
    expect(picks["Scene.001"].cameras).toEqual({ Camera: false, Camera_close: true });
  });

  it("сцена без данных probe v2 (легаси) не падает — пустые слои/камеры", () => {
    const picks = buildDefaultPicks([{
      name: "Scene", frame_start: 1, frame_end: 10, camera: null,
      engine: "CYCLES", output_path: "", file_format: "PNG",
    }], "Scene");
    expect(picks.Scene.layers).toEqual({});
    expect(picks.Scene.cameras).toEqual({});
  });
});

describe("countNew", () => {
  it("пустой выбор -> 0 создать, 0 уже есть", () => {
    expect(countNew([], [])).toEqual({ create: 0, existing: 0 });
  });

  it("нет живых участников -> все селекции новые", () => {
    const sels = [{ scene: "Scene", view_layer: "ViewLayer", camera: "Camera" }];
    expect(countNew(sels, [])).toEqual({ create: 1, existing: 0 });
  });

  it("дифф с частично существующими участниками связки", () => {
    const sels = [
      { scene: "Scene", view_layer: "ViewLayer", camera: "Camera" },
      { scene: "Scene", view_layer: "ViewLayer", camera: "Camera_close" },
      { scene: "Scene", view_layer: "Volumetrics", camera: "Camera" },
    ];
    const bundleJobs = [
      bundleJob({ scene: "Scene", view_layer: "ViewLayer", camera: "Camera" }), // исходная задача
      bundleJob({ scene: "Scene", view_layer: "ViewLayer", camera: "Camera_close" }), // уже созданный клон
    ];
    expect(countNew(sels, bundleJobs)).toEqual({ create: 1, existing: 2 });
  });

  it("участник с view_layer=null не матчит селекцию с конкретным слоем", () => {
    const sels = [{ scene: "Scene", view_layer: "ViewLayer", camera: "Camera" }];
    // легаси-задача той же сцены без вариантных полей — не должна маскировать
    // клон под «уже существует»
    const bundleJobs = [bundleJob({ scene: "Scene", view_layer: null, camera: null })];
    expect(countNew(sels, bundleJobs)).toEqual({ create: 1, existing: 0 });
  });
});
