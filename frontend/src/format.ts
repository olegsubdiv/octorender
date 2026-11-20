import { t } from "./strings";
import type { FrameInfo, Job } from "./types";

export function progressPct(job: Job): number {
  if (job.status === "DONE") return 100;
  if (!job.frames_total) return 0;
  return Math.round((job.frames_done / job.frames_total) * 100);
}

/**
 * Секция «Завершённые»: DONE/ERROR/CANCELED, но НЕ активная задача —
 * у ERROR может ещё крутиться хвост рендера или доставки (current_frame /
 * local_phase), такая карточка остаётся в очереди до полной остановки.
 */
export function splitFinished(jobs: Job[]): { pending: Job[]; finished: Job[] } {
  const isFinished = (j: Job) =>
    (j.status === "DONE" || j.status === "ERROR" || j.status === "CANCELED")
    && j.local_phase == null && j.current_frame == null;
  return {
    pending: jobs.filter((j) => !isFinished(j)),
    finished: jobs.filter(isFinished),
  };
}

export function basename(path: string): string {
  return path.split(/[\\/]/).pop() ?? path;
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (h) return `${h} ${t("durH")} ${String(m).padStart(2, "0")} ${t("durM")}`;
  if (m) return `${m} ${t("durM")} ${sec} ${t("durS")}`;
  return `${sec} ${t("durS")}`;
}

export function formatDurationShort(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} ${t("durS")}`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} ${t("durM")}`;
  return `${Math.floor(m / 60)} ${t("durH")} ${m % 60} ${t("durM")}`;
}

export function formatClock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function etaSeconds(job: Job): number | null {
  if (job.avg_frame_seconds == null) return null;
  return (job.frames_total - job.frames_done) * job.avg_frame_seconds;
}

/**
 * B41: подпись состояния в шапке очереди. Тумблер выключен — «рендер
 * выключен»; включен и есть активная задача (анализ/рендер) — «рендер идёт»;
 * включен, но работать нечему — «рендер завершён».
 */
export function renderStatusKey(
  renderOn: boolean, anyActive: boolean,
): "renderGoing" | "renderFinished" | "renderOffSub" {
  if (!renderOn) return "renderOffSub";
  return anyActive ? "renderGoing" : "renderFinished";
}

/**
 * B34: суммарная оценка «осталось ≈» по очереди. Сумма etaSeconds по живым
 * включённым задачам, у которых уже есть avg_frame_seconds. Оценка честно
 * приблизительная: задачи без статистики не учитываются, а параллельный
 * рендер несколькими узлами её сокращает — поэтому в UI знак «≈».
 */
export function queueEtaSeconds(jobs: Job[]): number | null {
  const total = jobs
    .filter((j) =>
      j.enabled
      && j.status !== "DONE" && j.status !== "ERROR" && j.status !== "CANCELED"
      && j.avg_frame_seconds != null)
    .reduce((s, j) => s + (etaSeconds(j) ?? 0), 0);
  return total > 0 ? total : null;
}

// Скраб-превью: 10 равномерных кадров диапазона, индекс 0..9 → номер кадра.
// Для 1..90 даёт 1, 11, 21, 31, 41, 50, 60, 70, 80, 90 (спека §2).
export function scrubFrame(start: number, end: number, index: number): number {
  return Math.round(start + (index * (end - start)) / 9);
}

export function sortOrderBetween(prev?: number, next?: number): number {
  if (prev == null && next == null) return 1;
  if (prev == null) return next! - 1;
  if (next == null) return prev + 1;
  return (prev + next) / 2;
}

export function sortedJobs(jobs: Job[]): Job[] {
  return [...jobs].sort(
    (a, b) => a.sort_order - b.sort_order || a.created_at - b.created_at);
}

/**
 * Новый sort_order для карточки, переставленной в позицию `to` (индекс в
 * текущем отсортированном списке `ordered`). `overActive` — задачу бросили на
 * панель текущего рендера: ставим её перед активной («рендерить следующим»).
 */
export function reorderSortValue(
  ordered: { id: string; sort_order: number }[],
  id: string, to: number, overActive: boolean, activeSortOrder: number | null,
): number {
  if (overActive && activeSortOrder != null) return activeSortOrder - 1;
  const without = ordered.filter((j) => j.id !== id);
  return sortOrderBetween(without[to - 1]?.sort_order, without[to]?.sort_order);
}

export function isFileDrag(types: readonly string[]): boolean {
  return types.includes("Files");
}

/**
 * N возрастающих sort_order строго между prev и next — векторизация
 * sortOrderBetween для группового переноса связки (Task 10, гармошка):
 * при n=1 даёт РОВНО то же значение, что sortOrderBetween(prev, next) —
 * общая формула ниже — линейная интерполяция step=(next-prev)/(n+1) — при
 * n=1 сводится к (prev+next)/2, её частному случаю. Крайние случаи (одной из
 * границ нет — блок несут в начало/конец списка) обобщают тот же паттерн
 * sortOrderBetween (next-1 / prev+1 / 1) на n значений подряд.
 */
export function spreadBetween(prev: number | undefined, next: number | undefined, n: number): number[] {
  if (n <= 0) return [];
  if (prev == null && next == null) return Array.from({ length: n }, (_, i) => i + 1);
  if (prev == null) return Array.from({ length: n }, (_, i) => next! - (n - i));
  if (next == null) return Array.from({ length: n }, (_, i) => prev + i + 1);
  const step = (next - prev) / (n + 1);
  return Array.from({ length: n }, (_, i) => prev + step * (i + 1));
}

/**
 * B36: «пользователь смотрит хвост лога» — прокрутка у нижнего края (с
 * люфтом slack px). Пока это так, панель лога автоприлипает к новым записям;
 * ручной скролл вверх прилипание отключает до возвращения к хвосту.
 */
export function isNearBottom(
  scrollTop: number, clientHeight: number, scrollHeight: number, slack = 12,
): boolean {
  return scrollTop + clientHeight >= scrollHeight - slack;
}

/** B39: «24.07 21:15» — компактные дата и время для инфо-строки шапки окна. */
export function formatDateTime(tsSeconds: number): string {
  const d = new Date(tsSeconds * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/**
 * B39: время завершения задачи = максимум finished_at по DONE-кадрам.
 * Отдельной колонки у задачи нет, а кадры в окне уже опрашиваются — считаем
 * из них. null: кадров нет / ещё не всё готово типизировано / легаси-кадры
 * без finished_at.
 */
export function jobFinishedAt(frames: FrameInfo[]): number | null {
  let max: number | null = null;
  for (const f of frames) {
    if (f.status === "DONE" && f.finished_at != null && (max == null || f.finished_at > max)) {
      max = f.finished_at;
    }
  }
  return max;
}
