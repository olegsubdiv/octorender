import type { JobPatch } from "../../api";
import type { Job } from "../../types";
import { buildPatch, initialValues, type FormValues } from "./use-job-form";

/**
 * Живые участники связки задачи `job`: сама задача плюс все остальные строки
 * из снапшота стора `jobs` с тем же `bundle_id`, отсортированные по
 * `created_at` (спека, п.5 «нумерация k/n динамическая»). Задача вне связки
 * (bundle_id === null) — связка из одного элемента, самой задачи.
 *
 * `job` включается явно, а не через `jobs.find` — вызывающий код (JobWindow)
 * может держать более свежую версию задачи, чем успел долететь снапшот
 * стора; свежие поля формы не должны теряться из-за гонки.
 *
 * Понятия «удалённого» участника в модели нет: DELETE вычищает строку из БД
 * и, соответственно, из `jobs` — фильтр по bundle_id уже даёт только живых.
 */
export function bundleMembers(jobs: Job[], job: Job): Job[] {
  if (!job.bundle_id) return [job];
  const members = [job, ...jobs.filter((j) => j.bundle_id === job.bundle_id && j.id !== job.id)];
  // Тай-брейк по id — детерминированный порядок для задач с одинаковым
  // created_at (клоны создаются пачкой в одной транзакции, секунды совпадают).
  return members.sort((a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id));
}

/**
 * Позиция задачи в списке живых участников связки — «k/n» бейджа шапки и
 * секции СВЯЗКИ. Стабильного «имени» у клона нет (спека, п.5): удаление
 * участника из середины списка (переданного без него) сдвигает номера
 * оставшихся — счётчик всегда пересчитывается от актуального списка, не
 * хранится в задаче.
 */
export function bundleIndex(job: Job, members: Job[]): { k: number; n: number } {
  const idx = members.findIndex((m) => m.id === job.id);
  return { k: idx === -1 ? 1 : idx + 1, n: members.length };
}

/**
 * Подпись участника связки для чипов (BundleSection) и текста ошибки
 * «применить ко всей связке» — единая точка форматирования, чтобы оба места
 * не могли разойтись. `asInFile` — локализованная подпись для NULL-поля
 * («как в файле»), передаётся вызывающим кодом: модуль остаётся чистым и не
 * тянет strings.ts/язык внутрь.
 */
export function bundleMemberLabel(m: Job, asInFile: string): string {
  return `${m.view_layer ?? asInFile} · ${m.camera ?? asInFile}`;
}

/**
 * Диф формы против исходной задачи, ограниченный полями, которые «применить
 * ко всей связке» вообще разрешено рассылать (спека, п.4): диапазон, версия
 * Blender, путь вывода, доп. аргументы. `scene` сознательно не входит даже в
 * список сравнения — сцена (как и слой/камера) идентичность клона, её PATCH
 * /api/jobs/{id} не принимает вовсе для вариантных задач, а для обычной цели
 * рассылки означало бы подменить не тот параметр не у той задачи.
 */
export function buildBundleDiff(job: Job, values: FormValues): JobPatch {
  const init = initialValues(job);
  const full = buildPatch(values);
  const diff: JobPatch = {};
  if (values.frameStart !== init.frameStart) diff.frame_start = full.frame_start;
  if (values.frameEnd !== init.frameEnd) diff.frame_end = full.frame_end;
  if (values.blenderId !== init.blenderId) diff.blender_id = full.blender_id;
  if (values.output !== init.output) diff.output_override = full.output_override;
  if (values.extraArgs !== init.extraArgs) diff.extra_args = full.extra_args;
  return diff;
}
