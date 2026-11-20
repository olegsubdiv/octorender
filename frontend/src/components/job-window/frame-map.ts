import type { FrameInfo } from "../../types";
// Minor (whole-branch ревью): segmentTitle раньше был захардкожен на
// русском в обход словаря. Модуль чистый (без React), но прецедент в
// кодовой базе уже есть — format.ts тоже чистый модуль и импортирует t()
// напрямую, отдельного «языка для чистых функций» заводить не нужно.
import { t } from "../../strings";

// Выше этого числа кадров карта переключается с «квадратик на кадр» на
// агрегированную полосу: секвенции за 1000 кадров дали бы 60+ рядов в
// панели шириной 384px.
export const FRAME_MAP_MAX_CELLS = 400;

export interface Segment {
  from: number;
  to: number;
  counts: Record<string, number>;
  dominant: string;
}

export function buildSegments(
  frames: FrameInfo[],
  frameStart: number,
  frameEnd: number,
  maxCells: number,
): Segment[] {
  const total = frameEnd - frameStart + 1;
  if (total <= 0) return [];

  const byFrame = new Map<number, string>();
  for (const f of frames) byFrame.set(f.frame, f.status);

  const segCount = Math.min(total, maxCells);
  const per = total / segCount;
  const segments: Segment[] = [];

  for (let i = 0; i < segCount; i++) {
    const from = frameStart + Math.round(i * per);
    const to = frameStart + Math.round((i + 1) * per) - 1;
    const counts: Record<string, number> = {};
    for (let fr = from; fr <= to; fr++) {
      // отсутствующая строка кадра = ещё не заведён = PENDING
      const st = byFrame.get(fr) ?? "PENDING";
      counts[st] = (counts[st] ?? 0) + 1;
    }
    let dominant = "PENDING";
    let best = -1;
    for (const [st, n] of Object.entries(counts)) {
      if (n > best) { best = n; dominant = st; }
    }
    segments.push({ from, to, counts, dominant });
  }
  return segments;
}

const LABEL_KEYS: Record<string, string> = {
  DONE: "frameStatusDone", RENDERING: "frameStatusRendering",
  PENDING: "frameStatusPending", FAILED: "frameStatusFailed",
};

export function segmentTitle(s: Segment): string {
  const parts = Object.entries(s.counts)
    .map(([st, n]) => `${n} ${LABEL_KEYS[st] ? t(LABEL_KEYS[st]) : st.toLowerCase()}`);
  return s.from === s.to
    ? `${t("frameLabelSingle").replace("{n}", String(s.from))} · ${parts.join(", ")}`
    : `${t("frameLabelRange")
        .replace("{from}", String(s.from)).replace("{to}", String(s.to))}: ${parts.join(", ")}`;
}

/**
 * B35: какой кадр показывает превью окна. Приоритет: наведённый →
 * закреплённый → живой режим (последний готовый, как раньше); null —
 * готовых кадров нет вообще (плейсхолдер).
 */
export function displayedFrame(
  hover: number | null, pinned: number | null, framesDone: number,
): number | null {
  return hover ?? pinned ?? (framesDone > 0 ? framesDone : null);
}

/**
 * B35: квадратик интерактивен только у одиночного DONE-кадра — агрегат
 * разворачивается кликом как раньше, не-DONE кадры инертны (спека).
 */
export function isPickable(s: Segment): boolean {
  return s.from === s.to && s.dominant === "DONE";
}
