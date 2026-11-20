import type { Job } from "../../types";

/** owner_id === null — легаси-строки и задачи до сетевого этапа: они свои. */
export function isJobForeign(job: Job, selfNodeId: string | null): boolean {
  return job.owner_id != null && job.owner_id !== selfNodeId;
}

/** Зеркалит серверный гейт api.patch_job: 403 чужому, 409 при RENDERING/ANALYZING. */
export function isEditLocked(job: Job, isForeign: boolean): boolean {
  return isForeign || job.status === "RENDERING" || job.status === "ANALYZING";
}

export function canRetry(job: Job): boolean {
  return job.status === "ERROR" || job.status === "CANCELED";
}

export type LockReason = "foreign" | "rendering" | "analyzing" | null;

export function lockReason(job: Job, isForeign: boolean): LockReason {
  if (isForeign) return "foreign";
  if (job.status === "RENDERING") return "rendering";
  if (job.status === "ANALYZING") return "analyzing";
  return null;
}

export type TrashAction = "delete" | "hide";

/** Что делает корзина (спека 2026-07-26): чужая DONE скрывается только на
 *  этом ПК, всё остальное — глобальное удаление (tombstone). */
export function trashAction(job: Job, selfNodeId: string | null): TrashAction {
  return isJobForeign(job, selfNodeId) && job.status === "DONE" ? "hide" : "delete";
}

/** «Очистить» у Завершённых: свои — удалить везде, чужие DONE — скрыть у
 *  себя; чужие ERROR/CANCELED массово не трогаем (вручную корзиной можно —
 *  это глобальное удаление, не для массовой кнопки). */
export function partitionFinished(finished: Job[], selfNodeId: string | null):
    { toDelete: Job[]; toHide: Job[] } {
  return {
    toDelete: finished.filter((j) => !isJobForeign(j, selfNodeId)),
    toHide: finished.filter((j) => trashAction(j, selfNodeId) === "hide"),
  };
}
