/** Полоса hero покрывает весь диапазон; отсутствующий кадр не подменяем соседним. */
export function progressScrubFrame(start: number, end: number, x: number, width: number): number | null {
  if (![start, end, x, width].every(Number.isFinite) || width <= 0
      || !Number.isInteger(start) || !Number.isInteger(end) || end < start) return null;
  const count = end - start + 1;
  return start + Math.min(count - 1, Math.max(0, Math.floor(x / width * count)));
}

/** Портал остаётся внутри viewport, даже если якорь у верхнего или бокового края. */
export function scrubPopupPosition(
  anchor: { left: number; top: number; bottom: number }, x: number,
  width: number, height: number, viewportWidth: number, viewportHeight: number,
): { left: number; top: number; above: boolean } {
  const margin = 8;
  const gap = 12;
  const cursor = anchor.left + x;
  const left = Math.max(margin, Math.min(cursor - width / 2, viewportWidth - width - margin));
  const above = anchor.top - gap - height >= margin;
  const preferredTop = above ? anchor.top - gap - height : anchor.bottom + gap;
  const top = Math.max(margin, Math.min(preferredTop, viewportHeight - height - margin));
  return { left, top, above };
}

/** Повторяем недоступный кадр с паузами, но не опрашиваем бесконечно EXR/отсутствующий файл. */
export function scrubRetryDelay(attempt: number): number | null {
  return Number.isInteger(attempt) && attempt >= 0 && attempt < 5 ? 1000 * 2 ** attempt : null;
}
