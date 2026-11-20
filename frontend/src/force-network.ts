/**
 * Спека 2026-09-21: галочка «всё равно рендерить по сети». Решение юзера
 * (2-й заход того же дня): БЕЗ ОГОВОРОК — при любых варнингах, зеркало
 * бэкенда QueueManager.network_allowed. Галочка показывается, когда есть
 * хоть один варнинг.
 */
export function canForceNetwork(warnings: string[]): boolean {
  return warnings.length > 0;
}

/** Заголовок плашки варнингов: локальный рендер или принудительно по сети. */
export function warningsTitleKey(job: { warnings: string[]; force_network?: boolean }):
  "localOnly" | "forcedNetwork" {
  return job.force_network && canForceNetwork(job.warnings) ? "forcedNetwork" : "localOnly";
}
