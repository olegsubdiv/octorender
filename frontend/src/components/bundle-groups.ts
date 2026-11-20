import type { Job } from "../types";

export type BundleGroup = { bundleId: string | null; jobs: Job[] };

/**
 * Гармошка связки в очереди (спека, раздел «Очередь: гармошка и групповой
 * drag»): чистая функция «список задач → блоки». Вход уже отсортирован, как
 * рендерится очередь (SortableJobList вызывает поверх `sortedJobs`).
 *
 * Непрерывная (по порядку входного массива) последовательность из ≥2 задач с
 * одинаковым непустым `bundle_id` — блок с обводкой (`bundleId` заполнен).
 * Всё прочее — «остатки»: группы из ОДНОЙ задачи с `bundleId: null`, в том
 * числе задача со своим `bundle_id`, если её сосед(и) — не из той же связки
 * (вклинилась сторонняя задача или связка порвана иначе). Это ровно правило
 * черновика «вклинилась сторонняя задача → обводка исчезает, остаются
 * бейджи»: k/n на карточке считается отдельно (job-window/bundle.ts,
 * bundleIndex) по ВСЕМ живым участникам, а не по смежности — здесь же только
 * локальная смежность для решения «рисовать рамку или нет».
 */
export function groupByAdjacency(jobs: Job[]): BundleGroup[] {
  const groups: BundleGroup[] = [];
  let i = 0;
  while (i < jobs.length) {
    const id = jobs[i].bundle_id;
    if (id) {
      let j = i + 1;
      while (j < jobs.length && jobs[j].bundle_id === id) j++;
      const run = jobs.slice(i, j);
      groups.push(run.length >= 2 ? { bundleId: id, jobs: run } : { bundleId: null, jobs: run });
      i = j;
    } else {
      groups.push({ bundleId: null, jobs: [jobs[i]] });
      i++;
    }
  }
  return groups;
}

/**
 * Индексы блоков-соседей в НЕотфильтрованном `groups` (перетаскиваемый блок
 * ещё на своём месте, `fromIndex`) — между какими блоками приземлится
 * перетаскиваемый после отпускания в позиции `to`. Единая арифметика для
 * `resolveDropBounds` (sort_order) и для линии-индикатора/призрака в
 * SortableJobList — если бы каждый считал свои индексы отдельно, разъезд
 * визуала и коммита (round 2 ревью: критический off-by-one — призрак рисовал
 * правильно, коммит выше на один блок) был бы возможен снова.
 *
 * `to` — тот же индекс, что вычисляет pointermove (перебор ЦЕЛОГО списка
 * блоков, включая сам перетаскиваемый на месте fromIndex, ровно как в
 * одиночном drag/`ordered`, см. `reorderSortValue`, format.ts). Три случая
 * (не два!): `to < fromIndex` — блок ещё не проехал мимо своего исходного
 * места, соседи `to-1`/`to`; `to > fromIndex` — блок обогнал свою исходную
 * позицию, соседи сдвинуты на удалённый из расчёта перетаскиваемый блок:
 * `to`/`to+1` (БЕЗ вычитания единицы — это и была причина бага: вычитание
 * повторно применяло сдвиг, который уже учтён тем, что цикл pointermove
 * считает `to`, перебирая массив С перетаскиваемым блоком внутри); `to ===
 * fromIndex` — блок остался на месте, его настоящие соседи — `fromIndex-1`/
 * `fromIndex+1` (сам блок пропускается).
 */
export function dropNeighborIndices(
  fromIndex: number, to: number,
): { prevIndex: number; nextIndex: number } {
  if (to < fromIndex) return { prevIndex: to - 1, nextIndex: to };
  if (to === fromIndex) return { prevIndex: fromIndex - 1, nextIndex: fromIndex + 1 };
  return { prevIndex: to, nextIndex: to + 1 };
}

/**
 * Новые соседи перетаскиваемого блока — задачи (не блоки), между чьими
 * sort_order встанут значения участников (см. spreadBetween, format.ts).
 * `prev`/`next` — последняя/первая живая задача соседнего блока; `undefined`
 * на краю списка (переносится в самое начало/конец).
 */
export function resolveDropBounds(
  groups: BundleGroup[], fromIndex: number, to: number,
): { prev: Job | undefined; next: Job | undefined } {
  const { prevIndex, nextIndex } = dropNeighborIndices(fromIndex, to);
  const prevGroup = groups[prevIndex];
  const nextGroup = groups[nextIndex];
  return {
    prev: prevGroup?.jobs[prevGroup.jobs.length - 1],
    next: nextGroup?.jobs[0],
  };
}
