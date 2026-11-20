import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { t } from "../../strings";
import type { BlenderInfo, FrameInfo, Job, JobPaths, NetContext } from "../../types";
import { buildPatch, useJobForm } from "./use-job-form";
import { isEditLocked, isJobForeign } from "./gates";
import { bundleIndex, bundleMembers } from "./bundle";
import ConfirmPopover from "../ConfirmPopover";
import JobWindowHeader from "./JobWindowHeader";
import JobParamsPanel from "./JobParamsPanel";
import JobMonitorPanel from "./JobMonitorPanel";
import JobWindowFooter from "./JobWindowFooter";

export default function JobWindow({ job, jobs, blenders, selfNodeId, net, settings, onClose, onOpenJob, onError }: {
  job: Job;
  // Все задачи стора (Task 7) — отсюда вычисляется bundleJobs для
  // конструктора вариантов и секции СВЯЗКИ: живые участники связки задачи по
  // bundle_id (Task 8: теперь через bundleMembers из bundle.ts).
  jobs: Job[];
  blenders: BlenderInfo[];
  selfNodeId: string | null;
  net: NetContext | null;
  settings: Record<string, unknown>;
  onClose: () => void;
  // Task 8: «открыть →» в секции СВЯЗКИ переключает окно на клона — QueueView
  // прокидывает свой setOpenId без изменений.
  onOpenJob: (id: string) => void;
  onError: (e: Error) => void;
}) {
  const { values, set, dirty, reset } = useJobForm(job);
  const frameKey = JSON.stringify([job.id, job.scene, job.frame_start, job.frame_end]);
  const [frameData, setFrameData] = useState<{ key: string; value: FrameInfo[] } | null>(null);
  const [logData, setLogData] = useState<{ key: string; value: string } | null>(null);
  // В связке окно не размонтируется: до первого ответа новой задачи нельзя
  // показывать под её заголовком кадры, лог или пути предыдущей.
  const frames = frameData?.key === frameKey ? frameData.value : [];
  const log = logData?.key === job.id ? logData.value : "";
  const [busy, setBusy] = useState(false);
  const [pathData, setPathData] = useState<{ key: string; value: JobPaths } | null>(null);
  const paths = pathData?.key === frameKey ? pathData.value : null;
  // Крестик в шапке — единственный ВСЕГДА видимый триггер закрытия (в отличие
  // от футерной кнопки, которая сама даёт e.currentTarget); держим на него
  // ref как якорь-фолбэк для клика по оверлею, у которого своего маленького
  // DOM-узла для позиционирования нет.
  const closeIconRef = useRef<HTMLButtonElement>(null);
  // Round 2 ревью: якорь размером с весь модальный блок геометрически ломался
  // (preferAbove клал поповер над модалкой, а сверху почти нет места — верх
  // уезжал за экран). Якорим к маленькой кнопке-триггеру, которую передаёт
  // сам вызывающий (крестик шапки / «Закрыть» футера); preferAbove не
  // форсируем — даём compute() в ConfirmPopover решить по реальной геометрии
  // конкретной кнопки, для маленьких якорей его автофлип отрабатывает верно.
  const [closeAnchor, setCloseAnchor] = useState<HTMLElement | null>(null);
  // I1: смена сцены/диапазона у задачи с готовыми кадрами сбрасывает весь
  // прогресс (edit_job -> replace_frames) — спека требует предупреждать
  // перед этим тем же поповером-подтверждением, что и «Закрыть без
  // сохранения», а не слать PATCH молча.
  const [resetAnchor, setResetAnchor] = useState<HTMLElement | null>(null);
  // Round 2 ревью B-Task 8 (Critical): «открыть →» в BundleSection меняет
  // job-проп этого окна БЕЗ размонтирования — грязная форма текущей задачи
  // должна быть подтверждена явно, иначе useJobForm её (уже) сбросит под
  // новую задачу, но пользователь потеряет правки молча. Тот же паттерн
  // requestClose: id+якорь копятся в стейте, реальный onOpenJob зовётся
  // только после подтверждения (или сразу, если форма чистая).
  const [openTarget, setOpenTarget] = useState<{ id: string; anchor: HTMLElement } | null>(null);

  // Живые участники связки (bundle.ts, Task 8) — сортированы по created_at,
  // сама задача включена явно на случай, если её версия в jobs (снапшот
  // стора) отстала от свежего пропа. bundleIndex даёт «k/n» бейджа шапки.
  const bundleJobs = bundleMembers(jobs, job);
  const bundle = bundleIndex(job, bundleJobs);

  const isForeign = isJobForeign(job, selfNodeId);
  const locked = isEditLocked(job, isForeign);
  const canEdit = !isForeign;
  // Тот же паттерн, что ownerNameOf в QueueView.tsx:31-34 — имя ищем по
  // net.peers, а не по job напрямую, чтобы плашка в шапке показывала живое
  // имя узла, а не голый id.
  const ownerName = isForeign
    ? (net?.peers.find((p) => p.node_id === job.owner_id)?.name ?? null)
    : null;

  // Не перекрываем медленные опросы; cleanup запрещает старому ответу
  // подменить сведения уже выбранной задачи или нового диапазона.
  useEffect(() => {
    let active = true;
    let loading = false;
    const load = async () => {
      if (loading) return;
      loading = true;
      await Promise.allSettled([
        api.getJob(job.id).then((j) => {
          if (active) setFrameData({ key: frameKey, value: (j as { frames: FrameInfo[] }).frames });
        }),
        api.getLog(job.id).then((tx) => {
          if (active) setLogData({ key: job.id, value: tx.split("\n").slice(-200).join("\n") });
        }),
      ]);
      loading = false;
    };
    load();
    const id = setInterval(load, 2000);
    return () => { active = false; clearInterval(id); };
  }, [job.id, frameKey]);

  // B10: единственный запрос путей на всё окно (Task 12 round 2 — раньше
  // футер и монитор опрашивали /paths независимо друг от друга); держится в
  // стейте и прокидывается вниз обоим потребителям.
  // При обновлениях той же задачи старые пути живут до прихода свежих,
  // иначе кнопки мигали бы на каждом кадре.
  // frames_done и status в зависимостях — иначе пути замерзали бы на моменте
  // открытия окна: «Последний кадр» не видел бы дорендеренных кадров, а «весь
  // лог» оставался неактивным всю первую фазу рендера (лог-файл появляется при
  // переходе в RENDERING, до первого готового кадра). Находка ре-ревью Task 12.
  useEffect(() => {
    let active = true;
    api.jobPaths(job.id).then((value) => {
      if (active) setPathData({ key: frameKey, value });
    }).catch(() => {});
    return () => { active = false; };
  }, [job.id, frameKey, job.frames_done, job.status]);

  const doSave = async () => {
    setBusy(true);
    try {
      await api.patchJob(job.id, buildPatch(values));
      reset();
      onClose();
    } catch (e) {
      onError(e as Error);
      setBusy(false);
    }
  };

  // I1: сцена/диапазон меняют состав кадров (edit_job -> replace_frames),
  // сбрасывая уже отрендеренные — предупреждаем, только если что-то реально
  // потерялось бы (frames_done > 0 И сцена или диапазон правда изменились)
  const resetsProgress = job.frames_done > 0 && (
    values.scene !== job.scene ||
    values.frameStart !== job.frame_start ||
    values.frameEnd !== job.frame_end);

  const save = (anchor?: HTMLElement) => {
    if (resetsProgress) {
      setResetAnchor(anchor ?? closeIconRef.current);
      return;
    }
    doSave();
  };

  const requestClose = (anchor?: HTMLElement) => {
    if (!dirty) { onClose(); return; }
    // клик по фону-оверлею не даёт своего маленького DOM-узла — якоримся на
    // крестик шапки, он есть всегда (в отличие от кнопок правой группы
    // футера, которые при !canEdit не рендерятся)
    setCloseAnchor(anchor ?? closeIconRef.current);
  };

  // Обёртка над onOpenJob (см. комментарий у openTarget выше) — передаётся
  // вниз в BundleSection вместо «сырого» onOpenJob.
  const requestOpenJob = (id: string, anchor: HTMLElement) => {
    if (!dirty) { onOpenJob(id); return; }
    setOpenTarget({ id, anchor });
  };

  return (
    <div className="fixed inset-0 bg-black/70 flex items-center justify-center p-7 z-10"
         onClick={() => requestClose()}>
      <div onClick={(e) => e.stopPropagation()}
           className="bg-panel border border-white/10 rounded-[18px] flex flex-col overflow-hidden"
           style={{ width: "min(1280px, 100%)", height: "min(860px, 100%)" }}>
        <JobWindowHeader job={job} isForeign={isForeign} onClose={requestClose} ownerName={ownerName}
                         closeRef={closeIconRef} bundle={bundle.n >= 2 ? bundle : undefined}
                         frames={frames} />
        <div className="flex-1 min-h-0 grid" style={{ gridTemplateColumns: "1fr 384px" }}>
          <JobParamsPanel job={job} blenders={blenders} settings={settings}
                          values={values} set={set} locked={locked} canEdit={canEdit}
                          bundleJobs={bundleJobs} onOpenJob={requestOpenJob} onError={onError} />
          <JobMonitorPanel job={job} frames={frames} log={log} net={net} paths={paths} onError={onError} />
        </div>
        <JobWindowFooter job={job} canEdit={canEdit} dirty={dirty} busy={busy} settings={settings}
                         paths={paths} selfNodeId={selfNodeId} onSave={save} onClose={requestClose} onError={onError} />
      </div>
      {closeAnchor && (
        <ConfirmPopover
          anchor={closeAnchor}
          preferAbove={false}
          title={t("closeConfirmTitle")}
          explanation={t("discardChanges")}
          confirmLabel={t("close")}
          onCancel={() => setCloseAnchor(null)}
          onConfirm={() => { setCloseAnchor(null); onClose(); }}
        />
      )}
      {resetAnchor && (
        <ConfirmPopover
          anchor={resetAnchor}
          preferAbove={false}
          title={t("resetWarningTitle")}
          explanation={t("resetWarning")}
          confirmLabel={t("save")}
          onCancel={() => setResetAnchor(null)}
          onConfirm={() => { setResetAnchor(null); doSave(); }}
        />
      )}
      {openTarget && (
        <ConfirmPopover
          anchor={openTarget.anchor}
          preferAbove={false}
          title={t("switchJobConfirmTitle")}
          explanation={t("switchJobConfirmExplanation")}
          confirmLabel={t("openJob")}
          onCancel={() => setOpenTarget(null)}
          onConfirm={() => { const id = openTarget.id; setOpenTarget(null); onOpenJob(id); }}
        />
      )}
    </div>
  );
}
