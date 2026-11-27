import { type MouseEvent, type PointerEvent, useEffect, useRef, useState } from "react";
import { basename, etaSeconds, formatDurationShort, progressPct, scrubFrame } from "../format";
import { deliveryBadgeState, needsApproval, offlineContributor, workersOnJob } from "../net-ui";
import { t } from "../strings";
import type { Job, NetContext } from "../types";
import { api } from "../api";
import { progressScrubFrame } from "../scrub";
import { deletePopover, useOpenDeleteId } from "../deletePopover";
import { trashAction } from "./job-window/gates";
import WorkerAvatars from "./WorkerAvatars";
import Toggle from "./Toggle";
import StatusBadge from "./ui/StatusBadge";
import DeleteConfirmPopover from "./DeleteConfirmPopover";
import ScrubPreview from "./ScrubPreview";
import JobWarnings from "./JobWarnings";
import OpenOutputFolderButton from "./OpenOutputFolderButton";

const TrashIcon = () => (
  <svg width="13" height="14" viewBox="0 0 13 14" fill="none">
    <path d="M1.5 3.5h10M5 1.5h3M2.7 3.5l.7 8.2a1 1 0 0 0 1 .9h4.2a1 1 0 0 0 1-.9l.7-8.2"
          stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
  </svg>
);

export default function JobCard({ job, onOpen, onError, ownerName, net, hero = false, bundle }: {
  job: Job; onOpen?: () => void; onError: (e: Error) => void;
  ownerName?: string | null;
  net?: NetContext;
  hero?: boolean;
  // Task 10 (этап B): чип «k/n» связки (макет 399) — считает вызывающий код
  // (реюз bundleIndex из job-window/bundle.ts, там же живёт полный список
  // живых участников); JobCard сам список задач не получает и не хранит.
  bundle?: { k: number; n: number };
}) {
  const pct = progressPct(job);
  const eta = etaSeconds(job);
  const cardRef = useRef<HTMLDivElement>(null);
  const trashRef = useRef<HTMLButtonElement>(null);
  const progressRef = useRef<HTMLDivElement>(null);
  const confirmOpen = useOpenDeleteId() === job.id;
  // Сохраняем задачу и диапазон: при смене hero старое превью сразу исчезает.
  const [scrub, setScrub] = useState<{
    x: number; frame: number; index: number; jobId: string;
    start: number; end: number; hero: boolean;
  } | null>(null);
  const lastX = useRef(-999);
  useEffect(() => { setScrub(null); }, [job.id, job.scene, job.frame_start, job.frame_end, hero, confirmOpen]);

  const del = (e: MouseEvent) => {
    e.stopPropagation();
    deletePopover.toggle(job.id);   // поповер-подтверждение вместо нативного confirm
    setScrub(null);
  };

  // скраб по 10 равномерным кадрам; активная зона — карточка минус правые 160px
  // (тумблер «выполнять» и корзина). У hero отдельная зона — полоса прогресса.
  const onScrubMove = (e: PointerEvent<HTMLDivElement>) => {
    if (hero) return;
    if (confirmOpen || e.buttons !== 0 || e.pointerType === "touch") { setScrub(null); return; }
    const el = cardRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const x = e.clientX - r.left;
    const zone = r.width - 160;
    if (zone <= 0 || x < 0 || x > zone) { if (scrub) setScrub(null); return; }
    const i = Math.max(0, Math.min(Math.floor((x / zone) * 10), 9));
    const frame = scrubFrame(job.frame_start, job.frame_end, i);
    if (scrub && scrub.index === i && Math.abs(x - lastX.current) <= 2) return;
    lastX.current = x;
    setScrub({ x, frame, index: i, jobId: job.id, start: job.frame_start, end: job.frame_end, hero });
  };
  const onScrubLeave = () => { if (scrub) setScrub(null); };
  const onProgressScrubMove = (e: PointerEvent<HTMLDivElement>) => {
    if (!hero) return;
    if (confirmOpen || e.buttons !== 0 || e.pointerType === "touch") { setScrub(null); return; }
    const r = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - r.left;
    const frame = progressScrubFrame(job.frame_start, job.frame_end, x, r.width);
    if (frame == null) { setScrub(null); return; }
    const index = Math.min(9, Math.floor(Math.max(0, x / r.width) * 10));
    setScrub({ x, frame, index, jobId: job.id, start: job.frame_start, end: job.frame_end, hero });
  };
  const scrubAnchor = hero ? progressRef.current : cardRef.current;
  const visibleScrub = !confirmOpen && scrub?.jobId === job.id
    && scrub.start === job.frame_start && scrub.end === job.frame_end && scrub.hero === hero
    ? scrub : null;
  const approve = (e: MouseEvent) => {
    e.stopPropagation();
    api.setJobEnabled(job.id, true).catch(onError);
  };
  const retry = (e: MouseEvent) => {
    e.stopPropagation();
    api.retryJob(job.id).catch(onError);
  };
  const canRetry = job.status === "ERROR" || job.status === "CANCELED";
  const completed = job.status === "DONE";
  const emphasis = completed ? "opacity-65 hover:opacity-90 focus-within:opacity-100" : "";
  const workers = net ? workersOnJob(job.id, net.peers, net.self, net.selfActiveJobId, job.current_frame) : [];
  const renderingWorkers = workers.filter((worker) => worker.phase === "rendering");
  const preparing = job.status === "ANALYZING"
    || (job.local_phase != null && job.current_frame == null && renderingWorkers.length === 0);
  const ownerOnline = !net || !job.owner_id || job.owner_id === net.self?.node_id
    ? true
    : (net.peers.find((p) => p.node_id === job.owner_id)?.online ?? false);
  const delivery = deliveryBadgeState(job.frames_awaiting_delivery ?? 0, ownerOnline);
  const offline = net && job.status === "RENDERING" ? offlineContributor(job.id, net.peers) : null;
  const unapproved = needsApproval(job);
  // корзина на чужой DONE скрывает задачу локально вместо глобального удаления
  const selfId = net?.self?.node_id ?? null;
  const action = trashAction(job, selfId);
  // заливка прогресса: активная — фирменный градиент, готовая — зелёная,
  // остальные — нейтральная, чтобы очередь не пестрила
  const bar = completed ? "bg-ok"
    : job.status === "RENDERING" ? "bg-gradient-to-r from-accent2 to-accent"
    : "bg-white/20";
  return (
    <div ref={cardRef} onClick={onOpen}
         onPointerMove={onScrubMove} onPointerLeave={onScrubLeave}
         onPointerOverCapture={(e) => {
           if ((e.target as Element).closest("button, input")) setScrub(null);
         }}
         onPointerDown={() => setScrub(null)}
         className={`relative overflow-hidden rounded-[14px] bg-panel border border-border
                     px-[18px] pt-4 pb-3.5 flex flex-col gap-3 transition-[opacity,border-color]
                     hover:border-white/10${unapproved ? " pr-40" : ""}${
                     onOpen ? " cursor-pointer" : ""} ${emphasis}`}>
      {unapproved && (
        <button onClick={approve} title={t("approve")} aria-label={t("approve")}
                className="approve-target absolute right-4 top-1/2 -translate-y-1/2 z-10
                           inline-flex items-center gap-2 h-11 pl-3 pr-4 rounded-full
                           bg-accent text-[#1a120b] font-semibold ring-1 ring-white/15
                           hover:brightness-110 active:scale-95 transition">
          <span className="text-xl leading-none">✓</span>
          <span className="text-sm">{t("enabled")}</span>
        </button>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="flex min-w-0 flex-[1_1_22rem] items-center gap-2">
          <svg width="10" height="14" viewBox="0 0 10 14" fill="none"
               aria-hidden
               className="text-dim shrink-0 cursor-grab self-center">
            <circle cx="2.5" cy="2.5" r="1.3" fill="currentColor" />
            <circle cx="7.5" cy="2.5" r="1.3" fill="currentColor" />
            <circle cx="2.5" cy="7" r="1.3" fill="currentColor" />
            <circle cx="7.5" cy="7" r="1.3" fill="currentColor" />
            <circle cx="2.5" cy="11.5" r="1.3" fill="currentColor" />
            <circle cx="7.5" cy="11.5" r="1.3" fill="currentColor" />
          </svg>
          <span className="text-[15.5px] font-bold truncate">{basename(job.blend_path)}</span>
          {job.warnings.length > 0 && (
            <JobWarnings key={job.id} job={job} canChange={job.owner_id == null || job.owner_id === selfId} onError={onError} />
          )}
          {bundle && bundle.n >= 2 && (
            <span title={t("bundleBadgeTitle").replace("{k}", String(bundle.k)).replace("{n}", String(bundle.n))}
                  className="flex items-center gap-1 text-[11px] font-bold text-soft bg-accent/10
                             px-[7px] py-[2px] rounded-full shrink-0 tabular-nums">
              <svg width="10" height="10" viewBox="0 0 12 12" fill="none">
                <path d="M4.5 7.5L7.5 4.5M5 3l1-1a2.1 2.1 0 0 1 3 3l-1 1M7 9l-1 1a2.1 2.1 0 0 1-3-3l1-1"
                      stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
              </svg>
              {bundle.k}/{bundle.n}
            </span>
          )}
          {job.scene && (
            <span title={job.scene} className="max-w-32 min-w-0 truncate rounded-md bg-white/5 px-2 py-0.5 text-xs text-dim">
              {job.scene}
            </span>
          )}
          {ownerName && (
            <span className="text-xs text-accent bg-accent/10 px-2 py-0.5 rounded-md shrink-0"
                  title={`${t("foreignJob")}: ${ownerName}`}>
              {t("foreignJob")}
            </span>
          )}
        </div>
        <div className="ml-auto flex shrink-0 flex-wrap items-center justify-end gap-3">
          {job.avg_frame_seconds != null && (
            <span className="text-xs text-dim shrink-0 tabular-nums">
              {t("avgShort")} <b className="text-hi font-semibold">{formatDurationShort(job.avg_frame_seconds)}</b>
            </span>
          )}
          {eta != null && eta > 0 && !completed && (
            <span className="text-xs text-dim shrink-0 tabular-nums">
              {t("etaShort")} <b className="text-hi font-semibold">~ {formatDurationShort(eta)}</b>
            </span>
          )}
          <StatusBadge status={job.status} />
          {!unapproved && (
            <Toggle size="sm" checked={job.enabled} label={t("enabled")}
                    onChange={(v) => api.setJobEnabled(job.id, v).catch(onError)} />
          )}
          {canRetry && (
            <button onClick={retry} title={t("retry")} aria-label={t("retry")}
                    className="px-2.5 py-1.5 rounded-lg text-xs text-dim
                               hover:text-accent hover:bg-white/5 transition">{t("retry")}</button>
          )}
          {completed && <OpenOutputFolderButton key={job.id} jobId={job.id} onError={onError} />}
          <button ref={trashRef} onClick={del} title={action === "hide" ? t("hide") : t("del")}
                  aria-label={action === "hide" ? t("hide") : t("del")}
                  aria-expanded={confirmOpen}
                  className={`w-7 h-7 rounded-lg flex items-center justify-center transition
                              hover:text-err hover:bg-err/10 ${
                              confirmOpen ? "text-[#E37070] bg-[rgba(224,82,82,0.12)]" : "text-dim"}`}>
            <TrashIcon />
          </button>
        </div>
      </div>
      {preparing ? (
        <div className="flex items-center gap-3.5">
          <div className="indeterminate-bar relative flex-1 h-1.5 rounded-[3px]
                          bg-white/5 overflow-hidden" />
          {job.local_phase && (
            <span className="text-[12.5px] text-dim shrink-0">{job.local_phase}</span>
          )}
        </div>
      ) : (
        <div className="flex items-center gap-3.5">
          <div ref={progressRef} role="progressbar"
               aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}
               onPointerMove={onProgressScrubMove} onPointerLeave={hero ? onScrubLeave : undefined}
               className="flex-1 h-1.5 rounded-[3px] bg-white/5 overflow-hidden">
            <div className={`h-full rounded-[3px] transition-all ${bar}`}
                 style={{ width: `${pct}%` }} />
          </div>
          <span className="text-[12.5px] text-hi tabular-nums shrink-0">
            {job.frames_done} / {job.frames_total} {t("frames")}
          </span>
          <span className={`text-[13px] font-bold tabular-nums shrink-0 ${
            job.status === "RENDERING" ? "text-soft" : "text-mid"}`}>{pct}%</span>
        </div>
      )}
      {(renderingWorkers.length > 0 || delivery !== "none" || offline) && (
        <div className="flex items-center gap-3 text-xs">
          {renderingWorkers.length > 0 && <WorkerAvatars workers={renderingWorkers} />}
          {delivery !== "none" && (
            <span className={delivery === "warn" ? "text-warn" : "text-dim"}>
              ↑ {job.frames_awaiting_delivery} {t("awaitingDelivery")}
            </span>
          )}
          {offline && (
            <span className="text-warn" title={`${offline.name}: ${t("workerOfflineWarn")}`}>⚠</span>
          )}
        </div>
      )}
      {job.error && (
        <div className={`text-xs ${completed ? "text-dim" : "text-err"}`}>
          {completed ? t("noteLabel") : t("errorLabel")}: {job.error}
        </div>
      )}
      {confirmOpen && trashRef.current && (
        <DeleteConfirmPopover
          anchor={trashRef.current}
          preferAbove={hero}
          mode={action}
          explanation={action === "hide" ? t("hideConfirmExplanation")
            : hero ? t("delConfirmActive") : t("delConfirmQueue")}
          onCancel={() => deletePopover.close(job.id)}
          onConfirm={() => {
            deletePopover.close(job.id);
            (action === "hide" ? api.hideJob(job.id) : api.deleteJob(job.id))
              .catch(onError);
          }}
        />
      )}
      {visibleScrub && scrubAnchor && (
        <ScrubPreview key={JSON.stringify([job.id, visibleScrub.frame, job.scene, job.frame_start,
                      job.frame_end, job.frames_done, job.frames_awaiting_delivery])} card={scrubAnchor}
                      x={visibleScrub.x} frame={visibleScrub.frame}
                      index={visibleScrub.index} total={job.frame_end} jobId={job.id} />
      )}
    </div>
  );
}
