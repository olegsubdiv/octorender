import { useEffect, useState } from "react";
import { api } from "../../api";
import { t } from "../../strings";
import { pluralRu } from "../../net-ui";
import type { Job } from "../../types";
import type { FormValues } from "./use-job-form";
import { buildDefaultPicks, buildSelections, countNew, type VariantPicks } from "./variants";
import SectionLabel from "../ui/SectionLabel";

const card = "border border-white/10 rounded-[14px] bg-panel2 px-[18px] py-4 flex flex-col gap-3.5";
const createBtn = "h-[38px] px-4 rounded-[10px] border border-white/10 text-[13px] font-semibold " +
  "text-mid hover:text-hi hover:bg-white/5 transition disabled:opacity-40 " +
  "disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-mid";

function CheckBox({ on }: { on: boolean }) {
  return (
    <span className={`w-3 h-3 rounded-[3.5px] border flex items-center justify-center shrink-0 ${
      on ? "bg-accent border-accent" : "bg-transparent border-white/25"}`}>
      {on && (
        <svg width="8" height="6" viewBox="0 0 9 7" fill="none">
          <path d="M1 3.5L3.4 6 8 1" stroke="#16130F" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
      )}
    </span>
  );
}

// Чип слоя/камеры/коллекции — один и тот же визуал для всех трёх списков
// (макет mockup-template.html:599-621, функция chip() в скрипте макета),
// цвета переведены на токены проекта вместо CSS-переменных макета.
function Chip({ name, on, onClick }: { name: string; on: boolean; onClick: () => void }) {
  return (
    <span onClick={onClick}
          className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg cursor-pointer select-none
                     text-[12.5px] font-semibold border transition ${
                       on ? "bg-accent/10 border-accent/25 text-accent" : "bg-panel2 border-white/10 text-dim"}`}>
      <CheckBox on={on} />
      {name}
    </span>
  );
}

export default function VariantsSection({ job, values, bundleJobs, canEdit, onError }: {
  job: Job;
  values: FormValues;
  // Живые участники связки (включая саму задачу) — дифф-счётчик и body
  // POST /variants на бэке смотрят именно на них (спека, п.3 «повторное
  // создать — дифф»). Вызывающий код (JobWindow) обязан включить job сюда
  // сам, даже если job.bundle_id ещё не назначен.
  bundleJobs: Job[];
  canEdit: boolean;
  onError: (e: Error) => void;
}) {
  const sceneInfo = job.scenes.find((s) => s.name === values.scene) ?? null;
  // Легаси: scenes_json собран до probe v2 — у выбранной сцены нет ключа
  // view_layers вовсе (не пустой массив — пустой массив уже валиден и
  // означает «слоёв не нашли», но конструктор всё равно можно открывать).
  const legacy = sceneInfo?.view_layers === undefined;

  // Дефолт пересчитывается только при смене задачи, НЕ при каждой смене
  // values.scene в ПАРАМЕТРАХ — иначе клик по дропдауну сцены стирал бы уже
  // сделанный пользователем выбор в дереве конструктора.
  const [picks, setPicks] = useState<VariantPicks>(() => buildDefaultPicks(job.scenes, values.scene));
  useEffect(() => {
    setPicks(buildDefaultPicks(job.scenes, values.scene));
    // job.scenes/values.scene намеренно исключены из зависимостей — см. комментарий
    // выше: нужен ровно один сброс дерева выбора на смену job.id
  }, [job.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Коллекции — общий фильтр «выбранной сцены задачи» (спека): список и его
  // дефолт («как в файле», т.е. render из probe) завязаны на values.scene,
  // поэтому, в отличие от дерева слоёв/камер выше, пересчитываются и при
  // смене сцены в ПАРАМЕТРАХ — у другой сцены другой набор коллекций.
  const [collPicks, setCollPicks] = useState<Record<string, boolean>>(() =>
    Object.fromEntries((sceneInfo?.collections ?? []).map((c) => [c.name, c.render])));
  useEffect(() => {
    setCollPicks(Object.fromEntries((sceneInfo?.collections ?? []).map((c) => [c.name, c.render])));
  }, [job.id, values.scene]); // eslint-disable-line react-hooks/exhaustive-deps

  const [busy, setBusy] = useState(false);

  // ANALYZING: у сцены ещё нет данных для конструктора вовсе. isForeign
  // (canEdit=false): создание клонов — операция владельца, как и остальные
  // правки задачи (403 на бэке для чужого).
  if (!canEdit || job.status === "ANALYZING") return null;

  if (legacy) {
    return (
      <section className={card}>
        <SectionLabel>{t("variantsSection")}</SectionLabel>
        <span className="text-[13px] text-dim">{t("variantsLegacy")}</span>
      </section>
    );
  }

  const toggleScene = (name: string) =>
    setPicks((p) => ({ ...p, [name]: { ...p[name], on: !p[name].on } }));
  const toggleLayer = (scene: string, name: string) =>
    setPicks((p) => ({
      ...p, [scene]: { ...p[scene], layers: { ...p[scene].layers, [name]: !p[scene].layers[name] } },
    }));
  const toggleCamera = (scene: string, name: string) =>
    setPicks((p) => ({
      ...p, [scene]: { ...p[scene], cameras: { ...p[scene].cameras, [name]: !p[scene].cameras[name] } },
    }));
  const toggleColl = (name: string) =>
    setCollPicks((c) => ({ ...c, [name]: !c[name] }));

  const selections = buildSelections(picks);
  const { create, existing } = countNew(selections, bundleJobs);
  const taskWord = pluralRu(create, t("taskForms").split("|") as [string, string, string]);
  // Пустой снимок коллекций (в файле их нет) шлём как null — «не трогать»
  // на бэке, а не «выключить все коллекции».
  const collections = Object.entries(collPicks).map(([name, render]) => ({ name, render }));

  const doCreate = () => {
    if (selections.length === 0 || busy) return;
    setBusy(true);
    api.createVariants(job.id, { selections, collections: collections.length ? collections : null })
      .catch(onError)
      .finally(() => setBusy(false));
  };

  return (
    <section className={card}>
      <div className="flex items-center gap-2.5">
        <SectionLabel>{t("variantsSection")}</SectionLabel>
        <div className="flex-1" />
        <span className="text-xs text-dim">{t("variantsHint")}</span>
      </div>

      <div className="flex flex-col gap-2.5">
        {job.scenes.map((s) => {
          const pick = picks[s.name];
          if (!pick) return null;
          const nl = Object.values(pick.layers).filter(Boolean).length;
          const nc = Object.values(pick.cameras).filter(Boolean).length;
          return (
            <div key={s.name}
                 className={`rounded-[10px] border px-3.5 py-3 flex flex-col gap-2.5 ${
                   pick.on ? "border-white/10 bg-white/[0.02]" : "border-white/5"}`}>
              <div className="flex items-center gap-2.5 cursor-pointer select-none"
                   onClick={() => toggleScene(s.name)}>
                <CheckBox on={pick.on} />
                <span className={`text-[13.5px] font-bold ${pick.on ? "text-hi" : "text-dim"}`}>
                  {s.name}
                </span>
                <span className="text-xs text-dim">
                  {pick.on ? `${nl} × ${nc} = ${nl * nc}` : t("variantsSceneOff")}
                </span>
              </div>
              {pick.on && (
                <div className="flex flex-col gap-2 pl-[23px]">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim w-[52px] shrink-0">
                      {t("variantsLayersLabel")}
                    </span>
                    {Object.keys(pick.layers).map((n) => (
                      <Chip key={n} name={n} on={pick.layers[n]} onClick={() => toggleLayer(s.name, n)} />
                    ))}
                  </div>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim w-[52px] shrink-0">
                      {t("variantsCamerasLabel")}
                    </span>
                    {Object.keys(pick.cameras).map((n) => (
                      <Chip key={n} name={n} on={pick.cameras[n]} onClick={() => toggleCamera(s.name, n)} />
                    ))}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex items-center gap-1.5 flex-wrap">
          <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
            {t("variantsCollectionsSection")}
          </span>
          <span className="text-xs text-dim">{t("variantsCollectionsHint")}</span>
        </div>
        <div className="flex items-center gap-1.5 flex-wrap">
          {Object.keys(collPicks).map((n) => (
            <Chip key={n} name={n} on={collPicks[n]} onClick={() => toggleColl(n)} />
          ))}
        </div>
      </div>

      <div className="flex items-center gap-3.5 border-t border-white/10 pt-3">
        <span className="text-[13.5px] text-mid">
          {t("variantsWillCreate")
            .replace("{n}", String(create)).replace("{word}", taskWord).replace("{m}", String(existing))}
        </span>
        <div className="flex-1" />
        <button onClick={doCreate} disabled={create === 0 || busy} className={createBtn}>
          {create > 0
            ? t("variantsCreateButton").replace("{n}", String(create)).replace("{word}", taskWord)
            : t("variantsSelectPrompt")}
        </button>
      </div>
    </section>
  );
}
