import { useRef, useState } from "react";
import { api } from "../api";
import { native } from "../native";
import { t } from "../strings";
import { formatDurationShort, queueEtaSeconds, renderStatusKey, sortedJobs, splitFinished } from "../format";
import { currentRender, orderedJobs, pluralRu } from "../net-ui";
import SectionLabel from "../components/ui/SectionLabel";
import type { Job, NetContext } from "../types";
import type { StoreState } from "../store";
import CurrentRenderPanel from "../components/CurrentRenderPanel";
import SortableJobList from "../components/SortableJobList";
import JobCard from "../components/JobCard";
import { bundleIndex, bundleMembers } from "../components/job-window/bundle";
import { partitionFinished } from "../components/job-window/gates";
import JobWindow from "../components/job-window/JobWindow";
import Toggle from "../components/Toggle";
import ConfirmPopover from "../components/ConfirmPopover";

export default function QueueView({ state }: { state: StoreState }) {
  const [openId, setOpenId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [dropHint, setDropHint] = useState(false);
  // «очистить» в строке «Завершённые»: якорь кнопки для поповера подтверждения
  const [clearAnchor, setClearAnchor] = useState<HTMLElement | null>(null);
  const activePanelRef = useRef<HTMLDivElement | null>(null);
  const jobs = sortedJobs(state.jobs);
  const open = jobs.find((j) => j.id === openId);
  const reportError = (e: Error) => setActionError(e.message);
  const myId = state.settings["node_id"] as string | undefined;
  const render = currentRender(jobs, state.peers, myId ?? null);
  const active = render?.job;
  const progress = active?.current_frame != null ? state.lastProgress[active.id] : undefined;
  const queueEta = state.renderOn && active ? queueEtaSeconds(jobs) : null;
  const rest = jobs.filter((j) => j.id !== active?.id);
  const { pending, finished } = splitFinished(rest);
  const hasWaitingJobs = pending.some((j) => j.local_phase != null || j.status === "ANALYZING"
    || j.status === "RENDERING" || (j.status === "QUEUED" && j.enabled));
  // «очистить» у Завершённых: свои — удалить везде, чужие DONE — скрыть у
  // себя (спека 2026-07-26); считаем один раз для кнопки и поповера
  const { toDelete: finishedToDelete, toHide: finishedToHide } = partitionFinished(finished, myId ?? null);
  const ownerNameOf = (job: (typeof jobs)[number]) =>
    job.owner_id && job.owner_id !== myId
      ? (state.peers.find((p) => p.node_id === job.owner_id)?.name ?? job.owner_id.slice(0, 8))
      : null;
  // чип «k/n» связки (Task 10, макет 399) — по всем живым участникам
  // (state.jobs целиком, не только видимый в этой секции список)
  const bundleBadgeOf = (job: Job): { k: number; n: number } | undefined => {
    if (!job.bundle_id) return undefined;
    const idx = bundleIndex(job, bundleMembers(state.jobs, job));
    return idx.n >= 2 ? idx : undefined;
  };
  // свои — в перетаскиваемый список (sort_order реплицируется только для
  // своих задач), чужие — отдельным нередактируемым блоком в конце с меткой
  const restOrdered = orderedJobs(pending, myId ?? null);
  const isForeign = (job: Job) => job.owner_id != null && job.owner_id !== myId;
  const ownRest = restOrdered.filter((j) => !isForeign(j));
  const foreignRest = restOrdered.filter((j) => isForeign(j));
  const selfActiveJobId =
    (active?.current_frame != null ? active.id : null)
    ?? pending.find((j) => j.status !== "ANALYZING" && j.local_phase != null)?.id
    ?? null;
  const net: NetContext = {
    peers: state.peers,
    self: myId ? { node_id: myId, name: (state.node?.name ?? myId) } : null,
    selfActiveJobId,
  };

  const addFiles = (paths: string[]) => {
    if (paths.length) api.addJobs(paths).catch(reportError);
  };
  const pickAndAdd = async () => {
    const n = native();
    if (n) {
      const files = await n.pick_files().catch(() => null);
      if (files) addFiles(files);
    } else {
      const p = prompt("Путь к .blend:");
      if (p) addFiles([p.trim()]);
    }
  };
  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    // в приложении drop обрабатывает Python-слушатель pywebview (только ему
    // доступны полные пути файлов); здесь остаётся браузерный dev-фолбэк
    if (native()) return;
    if (e.dataTransfer.files.length) setDropHint(true);
  };

  return (
    <div className="px-9 py-7 min-h-full max-w-[1240px]" onDragOver={(e) => e.preventDefault()} onDrop={onDrop}>
      <header className="flex items-center gap-4 mb-6">
        <div className="flex flex-col gap-0.5">
          <h1 className="text-[26px] font-bold tracking-tight leading-tight">{t("queue")}</h1>
          <span className="text-[13px] text-dim">
            {jobs.length} {pluralRu(jobs.length, t("taskForms").split("|") as [string, string, string])}
            {" · "}{t(renderStatusKey(state.renderOn, active != null, hasWaitingJobs))}
            {queueEta != null && <>{" · "}{t("etaShort")} ≈ {formatDurationShort(queueEta)}</>}
          </span>
        </div>
        <div className="flex-1" />
        <div className="flex items-center rounded-[12px] border border-border bg-panel2 px-1.5 py-1">
          <Toggle size="md" tone="ok" checked={state.renderOn} label={t("render")}
                  onChange={(v) => api.setRender(v).catch(reportError)} />
        </div>
        <button onClick={pickAndAdd}
                className="flex items-center gap-2 px-[18px] py-[11px] rounded-[12px]
                           text-[13.5px] font-bold text-[#1a120b]
                           bg-gradient-to-br from-accent to-accent2
                           shadow-[0_4px_18px_rgba(240,105,47,0.25)]
                           hover:shadow-[0_4px_24px_rgba(240,105,47,0.45)]
                           active:scale-[0.98] transition">
          + {t("addJob")}
        </button>
      </header>
      {actionError && (
        <div className="mb-3 px-4 py-2 text-sm text-err bg-err/10 border border-err/40 rounded flex justify-between">
          <span>{actionError}</span>
          <button onClick={() => setActionError(null)} className="text-dim hover:text-white ml-4">✕</button>
        </div>
      )}
      {dropHint && (
        <div className="mb-3 px-4 py-2 text-sm text-warn bg-warn/10 border border-warn/40 rounded flex justify-between">
          <span>{t("dropHint")}</span>
          <button onClick={() => setDropHint(false)} className="text-dim hover:text-white ml-4">✕</button>
        </div>
      )}
      <div ref={activePanelRef} className="rounded-xl transition-shadow">
        <CurrentRenderPanel job={active ?? null}
                            frame={render?.frame ?? null}
                            progress={progress?.frame === render?.frame ? progress : undefined}
                            onOpen={() => active && setOpenId(active.id)}
                            onError={reportError}
                            ownerName={active ? ownerNameOf(active) : null}
                            net={net} />
      </div>
      <div className="mt-6 mb-3">
        <SectionLabel count={pending.length}>{t("inQueueLabel")}</SectionLabel>
      </div>
      {jobs.length === 0 ? (
        <div className="text-dim text-sm py-16 text-center">{t("noJobs")}</div>
      ) : (
        <>
          <SortableJobList jobs={ownRest}
                           onOpen={(id) => setOpenId(id)}
                           onError={reportError}
                           ownerName={ownerNameOf}
                           activeSortOrder={active ? active.sort_order : null}
                           activePanelRef={activePanelRef}
                           net={net}
                           allJobs={state.jobs} />
          {foreignRest.length > 0 && (
            <div className="flex flex-col gap-3 mt-3">
              {foreignRest.map((job) => (
                <div key={job.id} className="cursor-pointer" onClick={() => setOpenId(job.id)}>
                  <JobCard job={job} onError={reportError} ownerName={ownerNameOf(job)} net={net}
                           bundle={bundleBadgeOf(job)} />
                </div>
              ))}
            </div>
          )}
          {finished.length > 0 && (
            <>
              <div className="mt-7 mb-3 flex items-center gap-3">
                <SectionLabel count={finished.length}>{t("finished")}</SectionLabel>
                {/* свои — удалить везде, чужие DONE — скрыть на этом ПК (спека 2026-07-26) */}
                {finishedToDelete.length + finishedToHide.length > 0 && (
                  <button onClick={(e) => setClearAnchor(e.currentTarget)}
                          title={t("clearFinishedTitle")}
                          className="text-[11px] font-semibold text-dim hover:text-err
                                     transition whitespace-nowrap leading-none">
                    {t("clearFinished")}
                  </button>
                )}
              </div>
              <div className="flex flex-col gap-3">
                {finished.map((job) => (
                  <div key={job.id} className="cursor-pointer" onClick={() => setOpenId(job.id)}>
                    <JobCard job={job} onError={reportError} ownerName={ownerNameOf(job)} net={net}
                             bundle={bundleBadgeOf(job)} />
                  </div>
                ))}
              </div>
            </>
          )}
        </>
      )}
      {clearAnchor && (() => {
        const forms = t("taskForms").split("|") as [string, string, string];
        const explanation =
          finishedToHide.length === 0
            ? t("clearFinishedConfirmExplanation")
                .replace("{n}", String(finishedToDelete.length))
                .replace("{word}", pluralRu(finishedToDelete.length, forms))
            : finishedToDelete.length === 0
              ? t("clearFinishedConfirmForeignOnly").replace("{m}", String(finishedToHide.length))
              : t("clearFinishedConfirmMixed")
                  .replace("{n}", String(finishedToDelete.length))
                  .replace("{word}", pluralRu(finishedToDelete.length, forms))
                  .replace("{m}", String(finishedToHide.length));
        return (
          <ConfirmPopover
            anchor={clearAnchor}
            preferAbove={false}
            danger
            title={t("clearFinishedConfirmTitle")}
            explanation={explanation}
            confirmLabel={finishedToDelete.length > 0 ? t("del") : t("hide")}
            onCancel={() => setClearAnchor(null)}
            onConfirm={() => {
              setClearAnchor(null);
              finishedToDelete.forEach((j) => api.deleteJob(j.id).catch(reportError));
              finishedToHide.forEach((j) => api.hideJob(j.id).catch(reportError));
            }}
          />
        );
      })()}
      {open && <JobWindow job={open} jobs={state.jobs} blenders={state.blenders}
                          selfNodeId={myId ?? null} net={net}
                          settings={state.settings}
                          onClose={() => setOpenId(null)} onOpenJob={setOpenId}
                          onError={reportError} />}
    </div>
  );
}
