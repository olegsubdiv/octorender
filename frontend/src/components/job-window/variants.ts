import type { Job, SceneInfo, VariantSelection } from "../../types";

/**
 * Форма локального состояния конструктора: сцена -> вкл/выкл + отдельные
 * чекбоксы слоёв и камер по имени. Плоская структура из чипов (макет
 * mockup-template.html:588-612, state.sel в скрипте макета) — точечный
 * toggle одного чипа не требует пересборки всего дерева выбора.
 */
export interface ScenePick {
  on: boolean;
  layers: Record<string, boolean>;
  cameras: Record<string, boolean>;
}
export type VariantPicks = Record<string, ScenePick>;

/**
 * Дефолт конструктора (спека «Окно задачи: новые секции»): активная сцена
 * ЗАДАЧИ включена с её текущими use-слоями и активной камерой сцены;
 * остальные сцены — выключены. Слои/камеры выключенных сцен всё равно
 * предзаполняются тем же правилом: включить чекбокс сцены сразу даёт
 * осмысленный набор, а не пустое дерево, которое пришлось бы собирать руками.
 * Легаси-сцена без probe v2 (`view_layers`/`cameras` не пришли) даёт пустые
 * записи — вызывающий код (VariantsSection) не должен звать эту функцию для
 * легаси-задачи, но пустой объект тут безопаснее throw.
 */
export function buildDefaultPicks(scenes: SceneInfo[], activeScene: string): VariantPicks {
  const picks: VariantPicks = {};
  for (const s of scenes) {
    const layers: Record<string, boolean> = {};
    for (const vl of s.view_layers ?? []) layers[vl.name] = vl.use;
    const cameras: Record<string, boolean> = {};
    for (const cam of s.cameras ?? []) cameras[cam] = cam === s.camera;
    picks[s.name] = { on: s.name === activeScene, layers, cameras };
  }
  return picks;
}

/** Комбинаторика: для каждой включённой сцены — декартово произведение выбранных слоёв и камер. */
export function buildSelections(picks: VariantPicks): VariantSelection[] {
  const out: VariantSelection[] = [];
  for (const [scene, pick] of Object.entries(picks)) {
    if (!pick.on) continue;
    const layers = Object.keys(pick.layers).filter((n) => pick.layers[n]);
    const cameras = Object.keys(pick.cameras).filter((n) => pick.cameras[n]);
    for (const view_layer of layers) {
      for (const camera of cameras) out.push({ scene, view_layer, camera });
    }
  }
  return out;
}

// countNew сравнивает только эти три поля — принимает частичный Job, чтобы
// не обязывать вызывающий код (и тесты) собирать все поля целиком.
type BundleParticipant = Pick<Job, "scene" | "view_layer" | "camera">;

/**
 * Дифф-счётчик — зеркалит бэкенд (qm.create_variants, спека п.3 «Повторное
 * создать N — дифф»): селекция считается «уже есть», если среди живых
 * участников связки (включая саму задачу — вызывающий код обязан включить
 * её в bundleJobs) найдётся совпадение по (scene, view_layer, camera).
 * У задачи без вариантных полей view_layer/camera === null, а селекция
 * всегда несёт конкретное имя слоя/камеры — null никогда не равен строке,
 * поэтому такой участник ни с чем не матчится (что и требуется: легаси-клон
 * той же сцены не должен маскировать создание нового варианта).
 */
export function countNew(
  selections: VariantSelection[],
  bundleJobs: BundleParticipant[],
): { create: number; existing: number } {
  let existing = 0;
  for (const sel of selections) {
    const found = bundleJobs.some((j) =>
      j.scene === sel.scene && j.view_layer === sel.view_layer && j.camera === sel.camera);
    if (found) existing++;
  }
  return { create: selections.length - existing, existing };
}
