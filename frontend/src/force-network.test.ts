import { describe, expect, it } from "vitest";
import { canForceNetwork, warningsTitleKey } from "./force-network";

const PATH = ["Абсолютный путь: C:/tex.png", "Файл не найден: //x.png",
  "Автоупаковка не удалась: Blender упал"];

describe("canForceNetwork", () => {
  it("без варнингов галочка не нужна", () => expect(canForceNetwork([])).toBe(false));
  it("путевые варнинги форсируемы", () => expect(canForceNetwork(PATH)).toBe(true));
  it("неисправимые тоже форсируемы (решение юзера: без оговорок)", () => {
    for (const w of ["Композитор пишет файлы своими нодами (File Output) — …",
      "Основной выход композитора сцены не подключён — …",
      "Заданы доп. аргументы командной строки — …"]) {
      expect(canForceNetwork([w])).toBe(true);
      expect(canForceNetwork([...PATH, w])).toBe(true);
    }
  });
});

describe("warningsTitleKey", () => {
  it("флаг + форсируемые → «по сети»", () =>
    expect(warningsTitleKey({ warnings: PATH, force_network: true })).toBe("forcedNetwork"));
  it("без флага → локальный", () =>
    expect(warningsTitleKey({ warnings: PATH, force_network: false })).toBe("localOnly"));
  it("флаг при неисправимом варнинге — тоже «по сети»", () =>
    expect(warningsTitleKey({ warnings: ["Заданы доп. аргументы …"], force_network: true }))
      .toBe("forcedNetwork"));
});
