import { useRef, useState } from "react";
import { api } from "../../api";
import { pluralRu } from "../../net-ui";
import { t } from "../../strings";
import type { BlenderInfo, Job } from "../../types";
import type { FormValues } from "./use-job-form";
import { lockReason } from "./gates";
import { buildBundleDiff, bundleMemberLabel } from "./bundle";
import { TOKENS, hasTokens, resolveTokens } from "../../tokens";
import ConfirmPopover from "../ConfirmPopover";
import SectionLabel from "../ui/SectionLabel";
import VariantsSection from "./VariantsSection";
import BundleSection from "./BundleSection";
import JobWarnings from "../JobWarnings";

const input = "w-full bg-panel2 border border-white/10 rounded-[10px] px-3 py-2 text-[13px] " +
  "text-hi disabled:opacity-40 disabled:cursor-not-allowed";
const label = "flex flex-col gap-1.5 text-xs text-dim";
const card = "border border-white/10 rounded-[14px] bg-panel2 px-[18px] py-4 flex flex-col gap-3.5";

export default function JobParamsPanel({
  job, blenders, settings, values, set, locked, canEdit, bundleJobs, onOpenJob, onError,
}: {
  job: Job;
  blenders: BlenderInfo[];
  settings: Record<string, unknown>;
  values: FormValues;
  set: <K extends keyof FormValues>(key: K, value: FormValues[K]) => void;
  locked: boolean;
  canEdit: boolean;
  // Живые участники связки (включая саму задачу), уже отсортированные
  // bundleMembers — используются дифф-счётчиком конструктора вариантов,
  // секцией СВЯЗКИ и «применить ко всей связке» (Task 8) ниже.
  bundleJobs: Job[];
  // «открыть →» в секции СВЯЗКИ — JobWindow прокидывает requestOpenJob
  // (обёртку с гейтом на грязную форму, round 2 ревью B-Task 8), не сырой
  // onOpenJob; anchor нужен ей для позиционирования ConfirmPopover.
  onOpenJob: (id: string, anchor: HTMLElement) => void;
  onError: (e: Error) => void;
}) {
  // canEdit — единственный источник "чужая задача" в этом компоненте (сам
  // JobWindow вычисляет его как !isForeign), locked уже включает foreign,
  // rendering и analyzing — но подпись причины нужна только для двух
  // последних: у foreign причину уже объясняет плашка в шапке окна.
  const reason = lockReason(job, !canEdit);
  const reasonText = reason === "rendering" ? t("lockedRendering")
    : reason === "analyzing" ? t("lockedAnalyzing")
    : null;

  // Находка финального ревью 2026-07-24: view_layer/camera клона выбраны
  // под ЕГО текущую сцену (конструктор вариантов, B5) — смена сцены под
  // клоном рвёт эту идентичность (бэкенд отвечает 400, см. api.py
  // patch_job). Селект сцены блокируем зеркально бэкенд-гейту.
  const isCloneIdentity = Boolean(job.view_layer || job.camera);

  const pickScene = (name: string) => {
    set("scene", name);
    // Перенесено из JobEditModal.tsx:42-46 — смена сцены подставляет её
    // собственный диапазон кадров, чтобы не рендерить пустой хвост.
    const s = job.scenes.find((x) => x.name === name);
    if (s) { set("frameStart", s.frame_start); set("frameEnd", s.frame_end); }
  };

  const sceneInfo = job.scenes.find((s) => s.name === values.scene) ?? null;
  // settings.json правится руками и через PUT /api/settings без схемы на
  // бэке — render_modes может оказаться не массивом или содержать элемент
  // без name/args. Без санитизации modes.map упал бы при рендере панели,
  // а выбор кривого пресета уронил бы values.extraArgs.trim() (undefined).
  const rawModes = settings["render_modes"];
  const modes = Array.isArray(rawModes)
    ? rawModes.filter((m): m is { name: string; args: string } =>
        typeof m?.name === "string" && typeof m?.args === "string")
    : [];
  const argsWarn = values.extraArgs.trim().length > 0;

  // Task 8: «применить ко всей связке» (макет 518). otherBundleJobs — цель
  // рассылки; сама задача не патчится этим путём, её сохраняет обычная
  // кнопка «Сохранить» — избегаем двух разных путей записи одних и тех же
  // полей одной и той же задачи в одном клике.
  const otherBundleJobs = bundleJobs.filter((m) => m.id !== job.id);
  const applyRef = useRef<HTMLSpanElement>(null);
  const [confirmApply, setConfirmApply] = useState(false);
  const [applyBusy, setApplyBusy] = useState(false);
  const applyToBundle = async () => {
    setConfirmApply(false);
    setApplyBusy(true);
    const diff = buildBundleDiff(job, values);
    // Пустой диф (форма не менялась против исходной задачи) — рассылать
    // нечего; PATCH с пустым телом на каждого участника бессмыслен и только
    // грузит бэкенд (Minor, round 2 ревью B-Task 8).
    if (Object.keys(diff).length === 0) { setApplyBusy(false); return; }
    const asInFile = t("bundleAsInFile");
    // Последовательно (не Promise.all) — не заваливать бэкенд пачкой
    // параллельных PATCH на одну связку разом (спека, Task 8).
    for (const m of otherBundleJobs) {
      try {
        await api.patchJob(m.id, diff);
      } catch (e) {
        onError(new Error(`${bundleMemberLabel(m, asInFile)}: ${(e as Error).message}`));
      }
    }
    setApplyBusy(false);
  };

  return (
    <div className="overflow-y-auto px-[22px] py-5 flex flex-col gap-4">
      <section className={card}>
        <div className="flex items-center gap-2.5">
          <SectionLabel>{t("paramsSection")}</SectionLabel>
          {reasonText && <span className="text-xs text-soft">{reasonText}</span>}
          <div className="flex-1" />
          {canEdit && otherBundleJobs.length > 0 && (
            <span ref={applyRef}
                  onClick={() => { if (!applyBusy) setConfirmApply(true); }}
                  className={`text-xs font-semibold cursor-pointer ${
                    applyBusy ? "text-dim pointer-events-none" : "text-accent hover:text-soft"}`}>
              {t("bundleApplyLink").replace("{n}", String(otherBundleJobs.length))}
            </span>
          )}
        </div>
        <div className="grid grid-cols-3 gap-3">
          <label className={label}>
            {t("scene")}
            <select className={input} value={values.scene}
                    disabled={locked || !job.scenes.length || isCloneIdentity}
                    title={isCloneIdentity ? t("sceneLockedForClone") : undefined}
                    onChange={(e) => pickScene(e.target.value)}>
              {(job.scenes.length ? job.scenes : [{ name: job.scene }]).map((s) => (
                <option key={s.name} value={s.name}>{s.name}</option>
              ))}
            </select>
          </label>
          <label className={label}>
            {t("blenderVersion")}
            <select className={input} value={values.blenderId} disabled={locked}
                    onChange={(e) => set("blenderId", e.target.value)}>
              <option value="">—</option>
              {blenders.map((b) => <option key={b.id} value={b.id}>{b.version}</option>)}
            </select>
          </label>
          <div className={label}>
            {t("range")}
            <div className="flex gap-2">
              <input type="number" className={input} value={values.frameStart} disabled={locked}
                     onChange={(e) => set("frameStart", +e.target.value)} />
              <input type="number" className={input} value={values.frameEnd} disabled={locked}
                     onChange={(e) => set("frameEnd", +e.target.value)} />
            </div>
          </div>
        </div>
        <div className="flex flex-col gap-1.5">
          <label className={label}>
            {t("outputOverride")}
            <input className={input + " font-mono"} value={values.output} disabled={locked}
                   spellCheck={false} placeholder="C:\renders\shot_####"
                   onChange={(e) => set("output", e.target.value)} />
          </label>
          <div className="flex items-center gap-1.5 flex-wrap">
            {TOKENS.map((tk) => (
              <span key={tk} title={t("tokenAddTitle")}
                    onClick={() => { if (!locked) set("output", values.output + tk); }}
                    className={`text-[11px] font-mono rounded-lg border px-1.5 py-0.5 select-none transition ${
                      locked ? "opacity-40 cursor-not-allowed border-white/10 text-dim"
                             : "cursor-pointer border-white/10 text-dim hover:text-accent hover:border-accent/25"}`}>
                {tk}
              </span>
            ))}
          </div>
          {hasTokens(values.output) && (
            // B6: пример виден только когда в шаблоне есть известные токены —
            // {node}-подобные литералы пример не рисуют, показывать "пример:
            // {node}" без раскрытия было бы бессмысленным шумом.
            <div className="text-xs text-dim">
              {t("tokenExampleLabel")}{" "}
              <span className="font-mono text-mid">
                {resolveTokens(values.output, {
                  blend_path: job.blend_path,
                  scene: values.scene,
                  // Слой/камера не входят в форму (неизменяемы после
                  // создания задачи, спека B5) — берём значения самой
                  // задачи; у клона пример честно покажет его слой/камеру,
                  // у задачи без них — честную пустоту.
                  view_layer: job.view_layer,
                  camera: job.camera,
                  engine: job.engine,
                })}
              </span>{" "}
              · {t("tokenExampleNote")}
            </div>
          )}
        </div>
      </section>

      {job.status === "ANALYZING" ? (
        // Пока задача анализируется, длительность неизвестна — вместо инфо
        // о сцене показываем бегущую полосу и текущую фазу локального пайплайна.
        <section className={card}>
          <SectionLabel>{t("analyzing")}</SectionLabel>
          <div className="flex items-center gap-3.5">
            <div className="indeterminate-bar relative flex-1 h-1.5 rounded-[3px] bg-white/5 overflow-hidden" />
            {job.local_phase && <span className="text-[12.5px] text-dim shrink-0">{job.local_phase}</span>}
          </div>
        </section>
      ) : (
        <section className={card}>
          <div className="flex items-center gap-2">
            <SectionLabel>{t("sceneFromBlend")}</SectionLabel>
            {job.warnings.length > 0 && (
              <JobWarnings key={job.id} job={job} canChange={canEdit && !locked} onError={onError} />
            )}
          </div>
          <div className="grid grid-cols-4 gap-3">
            <div className="flex flex-col gap-1">
              <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
                {t("engineLabel")}
              </span>
              <span className="text-[13px] text-mid">{sceneInfo?.engine ?? "—"}</span>
            </div>
            <div className="flex flex-col gap-1">
              <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
                {t("formatLabel")}
              </span>
              <span className="text-[13px] text-mid">{sceneInfo?.file_format ?? "—"}</span>
            </div>
            <div className="flex flex-col gap-1">
              <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
                {t("cameraLabel")}
              </span>
              <span className="text-[13px] text-mid">{sceneInfo?.camera ?? "—"}</span>
            </div>
            <div className="flex flex-col gap-1 min-w-0">
              <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
                {t("blendOutputLabel")}
              </span>
              <span className="text-xs font-mono text-dim truncate" title={sceneInfo?.output_path ?? ""}>
                {sceneInfo?.output_path ?? "—"}
              </span>
            </div>
          </div>
        </section>
      )}

      {job.status === "ERROR" && job.error && (
        <section className="border border-err/25 rounded-[14px] bg-err/10 px-[18px] py-4">
          <div className="text-xs font-bold tracking-[0.09em] uppercase text-err mb-1.5">
            {t("errorLabel")}
          </div>
          <div className="text-[13px] text-err whitespace-pre-wrap">{job.error}</div>
        </section>
      )}

      {/* Task 8 (этап B): порядок секций выровнен по макету — ВАРИАНТЫ и
          СВЯЗКА встают между СЦЕНОЙ и ЗАПУСКОМ (Task 7 временно ставил
          ВАРИАНТЫ после ЗАПУСКА, СВЯЗКИ ещё не было). */}
      <VariantsSection job={job} values={values} bundleJobs={bundleJobs} canEdit={canEdit} onError={onError} />
      <BundleSection job={job} members={bundleJobs} onOpenJob={onOpenJob} />

      <section className={card}>
        <SectionLabel>{t("launchSection")}</SectionLabel>
        <div className="grid gap-3" style={{ gridTemplateColumns: "240px 1fr" }}>
          <label className={label}>
            {t("renderMode")}
            <select className={input} disabled={locked}
                    onChange={(e) => {
                      const preset = modes.find((m) => m.name === e.target.value);
                      if (preset) set("extraArgs", preset.args);
                    }}>
              <option value="">—</option>
              {modes.map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
            </select>
          </label>
          <label className={label}>
            {t("extraArgs")}
            <input className={input + " font-mono"} value={values.extraArgs} disabled={locked}
                   spellCheck={false} placeholder="--cycles-device OPTIX"
                   onChange={(e) => set("extraArgs", e.target.value)} />
          </label>
        </div>
        <div className="text-xs text-dim">
          {t("managerOwnedFlags")}
        </div>
        {argsWarn && (
          <div className="flex items-center gap-2 bg-accent/10 border border-accent/25
                          rounded-[10px] px-3.5 py-2 text-[13px] text-soft cursor-help"
               title={t("warnHintExtraArgs")}>
            ⚠ {t("extraArgsLocalOnly")}
          </div>
        )}
      </section>

      {confirmApply && applyRef.current && (
        <ConfirmPopover
          anchor={applyRef.current}
          preferAbove={false}
          title={t("bundleApplyConfirmTitle")}
          explanation={t("bundleApplyConfirmExplanation")
            .replace("{n}", String(otherBundleJobs.length))
            .replace("{word}", pluralRu(otherBundleJobs.length, t("taskForms").split("|") as [string, string, string]))}
          confirmLabel={t("apply")}
          onCancel={() => setConfirmApply(false)}
          onConfirm={applyToBundle}
        />
      )}
    </div>
  );
}
