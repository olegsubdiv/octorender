import { describe, expect, it } from "vitest";
import { warningHintKey } from "./warning-hints";

describe("warningHintKey", () => {
  it("File Output", () =>
    expect(warningHintKey(
      "Композитор пишет файлы своими нодами (File Output) — задача рендерится только на этом ПК",
    )).toBe("warnHintFileOutput"));
  it("неподключённый композитор", () =>
    expect(warningHintKey(
      "Основной выход композитора сцены не подключён — пропуск уже отрендеренных кадров отключён, задача рендерится только на этом ПК",
    )).toBe("warnHintCompositeUnlinked"));
  it("доп. аргументы", () =>
    expect(warningHintKey(
      "Заданы доп. аргументы командной строки — задача рендерится только на этом ПК",
    )).toBe("warnHintExtraArgs"));
  it("абсолютный путь", () =>
    expect(warningHintKey("Абсолютный путь: C:/tex/hdri.exr")).toBe("warnHintAbsPath"));
  it("путь вне проекта", () =>
    expect(warningHintKey("Путь выходит за папку проекта: ../shared/tex.png")).toBe("warnHintOutsideProject"));
  it("файл не найден", () =>
    expect(warningHintKey("Файл не найден: D:/old/tex.png")).toBe("warnHintFileMissing"));
  it("незнакомый текст — null", () =>
    expect(warningHintKey("что-то новое")).toBeNull());
});
