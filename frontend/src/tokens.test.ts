import { describe, expect, it } from "vitest";
import { TOKENS, hasTokens, resolveTokens } from "./tokens";
import type { TokenJob } from "./tokens";

// Тесты зеркалят backend/tests/test_tokens.py построчно (те же случаи).

function job(over: Partial<TokenJob> = {}): TokenJob {
  return {
    blend_path: "C:/proj/shot.blend", scene: "Shot",
    view_layer: "ViewLayer", camera: "Camera", engine: "CYCLES",
    ...over,
  };
}

describe("TOKENS", () => {
  it("пять известных токенов, как в backend/rman/tokens.py", () => {
    expect(TOKENS).toEqual(["{blend}", "{scene}", "{view_layer}", "{camera}", "{engine}"]);
  });
});

describe("hasTokens", () => {
  it("true для известного токена", () => {
    expect(hasTokens("//render/{scene}/")).toBe(true);
  });

  it("false без токенов", () => {
    expect(hasTokens("//render/flat/")).toBe(false);
  });

  it("false для пустой строки", () => {
    expect(hasTokens("")).toBe(false);
  });

  it("false для неизвестного токена ({node} отброшен насовсем, решение этапа A)", () => {
    expect(hasTokens("//render/{node}/")).toBe(false);
  });
});

describe("resolveTokens: каждый токен по отдельности", () => {
  it("{blend} — стем имени файла", () => {
    expect(resolveTokens("{blend}", job())).toBe("shot");
  });

  it("{blend} отбрасывает и директорию", () => {
    expect(resolveTokens("{blend}", job({ blend_path: "C:/a/b/proj.blend" }))).toBe("proj");
  });

  it("{blend} — путь с обратными слэшами (Windows)", () => {
    expect(resolveTokens("{blend}", job({ blend_path: "C:\\a\\b\\proj.blend" }))).toBe("proj");
  });

  it("{scene}", () => {
    expect(resolveTokens("{scene}", job())).toBe("Shot");
  });

  it("{view_layer}", () => {
    expect(resolveTokens("{view_layer}", job())).toBe("ViewLayer");
  });

  it("{camera}", () => {
    expect(resolveTokens("{camera}", job())).toBe("Camera");
  });

  it("{engine} нижним регистром", () => {
    expect(resolveTokens("{engine}", job({ engine: "CYCLES" }))).toBe("cycles");
  });

  it("несколько токенов в одном шаблоне", () => {
    expect(resolveTokens("//render/{scene}/{camera}_{engine}/", job()))
      .toBe("//render/Shot/Camera_cycles/");
  });
});

describe("resolveTokens: None/null-поля -> пустая строка", () => {
  it("scene = null", () => {
    expect(resolveTokens("{scene}", job({ scene: null as unknown as string }))).toBe("");
  });

  it("view_layer = null", () => {
    expect(resolveTokens("{view_layer}", job({ view_layer: null }))).toBe("");
  });

  it("camera = null", () => {
    expect(resolveTokens("{camera}", job({ camera: null }))).toBe("");
  });

  it("engine = null", () => {
    expect(resolveTokens("{engine}", job({ engine: null }))).toBe("");
  });

  it("blend_path = null -> пустой стем", () => {
    expect(resolveTokens("{blend}", job({ blend_path: null as unknown as string }))).toBe("");
  });
});

describe("resolveTokens: неизвестный токен остаётся литералом", () => {
  it("{node} — литерал", () => {
    expect(resolveTokens("{node}", job())).toBe("{node}");
  });

  it("неизвестный вперемешку с известными", () => {
    expect(resolveTokens("{scene}/{node}/{camera}", job())).toBe("Shot/{node}/Camera");
  });
});

it("шаблон без токенов не меняется", () => {
  expect(resolveTokens("//render/flat/", job())).toBe("//render/flat/");
});
