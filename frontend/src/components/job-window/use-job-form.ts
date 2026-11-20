import { useEffect, useRef, useState } from "react";
import type { Job } from "../../types";
import type { JobPatch } from "../../api";

export interface FormValues {
  scene: string;
  frameStart: number;
  frameEnd: number;
  blenderId: string;
  output: string;
  extraArgs: string;
}

export function initialValues(job: Job): FormValues {
  return {
    scene: job.scene,
    frameStart: job.frame_start,
    frameEnd: job.frame_end,
    blenderId: job.blender_id ?? "",
    output: job.output_override ?? "",
    extraArgs: job.extra_args ?? "",
  };
}

export function computeDirty(job: Job, v: FormValues): boolean {
  const init = initialValues(job);
  return (Object.keys(init) as (keyof FormValues)[])
    .some((k) => init[k] !== v[k]);
}

export function buildPatch(v: FormValues): JobPatch {
  return {
    scene: v.scene,
    frame_start: v.frameStart,
    frame_end: v.frameEnd,
    blender_id: v.blenderId || null,
    output_override: v.output.trim() || null,
    extra_args: v.extraArgs.trim() || null,
  };
}

/**
 * Решение «сбрасывать ли форму под входящим job» — вынесено из эффекта в
 * чистую функцию (round 2 ревью B-Task 8, Critical): «открыть →» в
 * BundleSection меняет job-проп у JobWindow БЕЗ remount (ключа у компонента
 * нет) — старый гейт «сбрасывать только если форма чистая» был рассчитан на
 * WS-обновления ТОЙ ЖЕ задачи (не затирать несохранённую правку под
 * пользователем), но молча глотал и смену id: правки задачи A утекали в
 * PATCH задачи B при переключении на клона со связки. Смена id обязана
 * сбрасывать форму БЕЗУСЛОВНО, независимо от dirty; гейт !dirty остаётся
 * только для повторных апдейтов ОДНОЙ и той же задачи.
 */
export function shouldResetForm(prevId: string | null, nextId: string, dirty: boolean): boolean {
  if (prevId !== nextId) return true;
  return !dirty;
}

export function useJobForm(job: Job) {
  const [values, setValues] = useState<FormValues>(() => initialValues(job));
  const dirty = computeDirty(job, values);
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  // Хранит id задачи с прошлого запуска эффекта — единственный источник
  // «это та же задача или другая» для shouldResetForm.
  const prevIdRef = useRef<string | null>(job.id);

  // Внешнее обновление задачи (WebSocket) НЕ затирает грязную форму — но
  // ТОЛЬКО пока это обновление той же задачи; смена задачи (см.
  // shouldResetForm) сбрасывает форму всегда.
  // Указатель (ревью-находка B-Task 8, заражение клона правками при смене
  // id): логика сброса вынесена в чистую shouldResetForm и закреплена
  // тестами (use-job-form.test.ts) — менять условие эффекта в обход неё нельзя.
  useEffect(() => {
    if (shouldResetForm(prevIdRef.current, job.id, dirtyRef.current)) {
      setValues(initialValues(job));
    }
    prevIdRef.current = job.id;
  }, [job]);

  const set = <K extends keyof FormValues>(key: K, value: FormValues[K]) =>
    setValues((s) => ({ ...s, [key]: value }));

  return { values, set, dirty, reset: () => setValues(initialValues(job)) };
}
