import { describe, expect, it } from "vitest";
import { progressScrubFrame, scrubPopupPosition, scrubRetryDelay } from "./scrub";

describe("progressScrubFrame", () => {
  it("покрывает все реальные кадры смещённого диапазона, а не десять образцов", () => {
    const frames = Array.from({ length: 91 }, (_, i) => progressScrubFrame(100, 190, i + 0.5, 91));
    expect(frames).toEqual(Array.from({ length: 91 }, (_, i) => 100 + i));
    expect(progressScrubFrame(100, 190, 45.5, 91)).toBe(145);
  });
  it("сохраняет точные края и ограничивает выход за полосу", () => {
    expect(progressScrubFrame(100, 190, 0, 600)).toBe(100);
    expect(progressScrubFrame(100, 190, 600, 600)).toBe(190);
    expect(progressScrubFrame(100, 190, -10, 600)).toBe(100);
    expect(progressScrubFrame(100, 190, 700, 600)).toBe(190);
  });
  it("один кадр не создаёт вымышленных кадров", () => {
    expect([0, 50, 100].map(x => progressScrubFrame(42, 42, x, 100))).toEqual([42, 42, 42]);
  });
  it("не предлагает кадр для неготового диапазона или нулевой ширины", () => {
    expect(progressScrubFrame(100, 0, 0, 100)).toBeNull();
    expect(progressScrubFrame(1, 90, 0, 0)).toBeNull();
    expect(progressScrubFrame(1, 90, NaN, 100)).toBeNull();
  });
});

describe("scrubPopupPosition", () => {
  it("держит поповер внутри боковых краёв viewport", () => {
    expect(scrubPopupPosition({ left: 0, top: 300, bottom: 306 }, 0, 224, 145, 800, 600).left).toBe(8);
    expect(scrubPopupPosition({ left: 500, top: 300, bottom: 306 }, 300, 224, 145, 800, 600).left).toBe(568);
  });
  it("показывает сверху, а при нехватке места снизу", () => {
    const above = scrubPopupPosition({ left: 100, top: 300, bottom: 306 }, 50, 224, 145, 800, 600);
    expect(above.above).toBe(true);
    expect(above.top).toBe(143);
    const below = scrubPopupPosition({ left: 100, top: 10, bottom: 16 }, 50, 224, 145, 800, 600);
    expect(below.above).toBe(false);
    expect(below.top).toBe(28);
  });
  it("ограничивает вертикальную позицию в тесном окне", () => {
    const pos = scrubPopupPosition({ left: 0, top: 120, bottom: 126 }, 20, 224, 145, 240, 200);
    expect(pos.top).toBe(47);
    expect(pos.top + 145).toBeLessThanOrEqual(192);
  });
});

describe("scrubRetryDelay", () => {
  it("даёт доставке кадра время завершиться после первого 404", () => {
    expect([0, 1, 2, 3, 4].map(scrubRetryDelay)).toEqual([1000, 2000, 4000, 8000, 16000]);
  });
  it("ограничивает повторные запросы отсутствующего или неподдерживаемого превью", () => {
    for (const attempt of [5, 6, 100, -1, NaN]) expect(scrubRetryDelay(attempt)).toBeNull();
  });
});
