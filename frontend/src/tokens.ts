// Копия backend/rman/tokens.py — источник правды бэкенд, менять синхронно.
// Раскрытие токенов пути вывода на бэкенде происходит ТОЛЬКО у владельца
// (queue_manager, спека B6); эта копия существует лишь ради живого примера
// в UI (JobParamsPanel) и никак не участвует в реальном раскрытии пути.
import { basename } from "./format";
import type { Job } from "./types";

export const TOKENS: string[] = ["{blend}", "{scene}", "{view_layer}", "{camera}", "{engine}"];

// Без флага "g" — используется в hasTokens (test()); для resolveTokens ниже
// собирается отдельный global-инстанс на каждый вызов, чтобы не делить
// stateful lastIndex между вызовами.
const KNOWN_SRC = "\\{(blend|scene|view_layer|camera|engine)\\}";

export type TokenJob = Pick<Job, "blend_path" | "scene" | "view_layer" | "camera" | "engine">;

// Аналог Path(...).stem бэкенда: basename без последнего расширения;
// имена без точки (или начинающиеся с точки, как ".blend") остаются как есть.
function stem(path: string): string {
  const base = basename(path);
  const dot = base.lastIndexOf(".");
  return dot > 0 ? base.slice(0, dot) : base;
}

export function hasTokens(template: string): boolean {
  return Boolean(template) && new RegExp(KNOWN_SRC).test(template);
}

/** Только известные токены; {xxx} неизвестный остаётся литералом.
 * None/null-поля -> пустая строка. Зеркалит backend/rman/tokens.py:resolve. */
export function resolveTokens(template: string, job: TokenJob): string {
  const vals: Record<string, string> = {
    blend: stem(job.blend_path || ""),
    scene: job.scene || "",
    view_layer: job.view_layer || "",
    camera: job.camera || "",
    engine: (job.engine || "").toLowerCase(),
  };
  return template.replace(new RegExp(KNOWN_SRC, "g"), (_m, name: string) => vals[name]);
}
