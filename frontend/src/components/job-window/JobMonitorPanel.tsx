import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { native } from "../../native";
import { etaSeconds, formatDurationShort, isNearBottom } from "../../format";
import { workersOnJob } from "../../net-ui";
import { t } from "../../strings";
import type { FrameInfo, Job, JobPaths, NetContext } from "../../types";
import { displayedFrame } from "./frame-map";
import FrameMap from "./FrameMap";
import FrameDetails from "./FrameDetails";
import { frameDetailTitle, previewFrame } from "./frame-details";
import SectionLabel from "../ui/SectionLabel";
import WorkerAvatars from "../WorkerAvatars";

export default function JobMonitorPanel({ job, frames, log, net, paths, onError }: {
  job: Job; frames: FrameInfo[]; log: string; net: NetContext | null;
  // Task 12 round 2: единственный запрос api.jobPaths поднят в JobWindow —
  // раньше футер и монитор опрашивали один и тот же роут независимо
  paths: JobPaths | null;
  onError: (e: Error) => void;
}) {
  const [imgFailed, setImgFailed] = useState(false);

  // Scope selections to the job and render settings. Read metadata from current
  // rows, never a stored snapshot, so polling and frame resets cannot show old times.
  const selectionScope = JSON.stringify([job.id, job.scene, job.frame_start, job.frame_end]);
  type Selection = { scope: string; frame: number; generation: number };
  const [hover, setHover] = useState<Selection | null>(null);
  const [pinned, setPinned] = useState<Selection | null>(null);
  const frameByNumber = new Map(frames.map((frame) => [frame.frame, frame]));
  const frameInfo = (frame: number): FrameInfo => frameByNumber.get(frame)
    ?? { frame, status: "PENDING", output_file: null };
  const validSelection = (value: Selection | null): number | null =>
    value?.scope === selectionScope && value.frame >= job.frame_start && value.frame <= job.frame_end
      && value.generation === (frameInfo(value.frame).generation ?? 0) ? value.frame : null;
  const hoverFrame = validSelection(hover);
  const pinnedFrame = validSelection(pinned);
  const selected = hoverFrame ?? pinnedFrame;
  const selectedInfo = selected == null ? null : frameInfo(selected);
  const picked = previewFrame(frames, hoverFrame, pinnedFrame);
  const shown = displayedFrame(picked, null, job.frames_done);
  const selectFrame = (frame: number): Selection => ({
    scope: selectionScope, frame, generation: frameInfo(frame).generation ?? 0,
  });

  useEffect(() => { setHover(null); setPinned(null); }, [selectionScope]);
  useEffect(() => {
    if (hover && hoverFrame == null) setHover(null);
    if (pinned && pinnedFrame == null) setPinned(null);
  }, [hover, hoverFrame, pinned, pinnedFrame]);
  useEffect(() => setImgFailed(false), [job.id, job.frames_done, picked]);

  // B36: автоприлипание лога к хвосту — пока пользователь у нижнего края,
  // каждое обновление лога докручивает панель вниз; ручной скролл вверх
  // прилипание снимает, возврат к хвосту — восстанавливает.
  const logRef = useRef<HTMLPreElement>(null);
  const stickToTail = useRef(true);
  useEffect(() => { stickToTail.current = true; }, [job.id]);
  useEffect(() => {
    const el = logRef.current;
    if (el && stickToTail.current) el.scrollTop = el.scrollHeight;
  }, [log]);

  // Путь к файлу лога — считает бэк (фронт не знает data_dir), null пока лог
  // не создан задачей на этом узле; кнопка «весь лог» до тех пор неактивна
  // вместо открытия пустоты.
  const logPath = paths?.log_path ?? null;
  const openWholeLog = () => {
    if (logPath) native()?.open_path(logPath).catch(onError);
  };

  const isExr = (job.file_format ?? "").toUpperCase().startsWith("OPEN_EXR");
  const eta = etaSeconds(job);
  const workers = net ? workersOnJob(job.id, net.peers, net.self, net.selfActiveJobId, job.current_frame) : [];
  // Лог опрашивается только с этого ПК (JobWindow.tsx:41): если кадры тянут
  // другие узлы, их логи здесь не появятся — нужно явно об этом сказать.
  // Воркер мог уже дорендерить и пропасть из workersOnJob, но его кадры ещё
  // едут (frames_awaiting_delivery > 0) — их лог всё равно не наш.
  const hasRemoteWorkers = workers.some((w) => !w.isSelf) || job.frames_awaiting_delivery > 0;

  return (
    <div className="border-l border-white/10 bg-bg/40 p-[18px] flex flex-col gap-3.5
                    min-h-0 overflow-y-auto">
      <div className="aspect-video rounded-[12px] overflow-hidden relative shrink-0
                      bg-[radial-gradient(120%_90%_at_30%_20%,#3a3644_0%,#211f27_55%,#161419_100%)]
                      border border-white/5 flex items-center justify-center">
        {shown != null && !imgFailed ? (
          <img src={picked != null
                 ? api.frameThumbUrl(job.id, picked)
                 : api.previewUrl(job.id, job.frames_done)} alt=""
               className="w-full h-full object-contain" onError={() => setImgFailed(true)} />
        ) : (
          <span className="text-xs text-dim px-3 text-center">
            {isExr ? t("previewExr") : t("noPreview")}
          </span>
        )}
        {shown != null && !imgFailed && (
          <span className="absolute left-2.5 bottom-2.5 text-[11px] text-mid
                           bg-bg/70 px-2 py-0.5 rounded-md">
            {t("frameLabelShort")} {shown} · {t("previewCaption")}
            {pinnedFrame != null && picked === pinnedFrame && <> · {t("pinnedLabel")}</>}
          </span>
        )}
      </div>

      {/* Кадр/сэмплы/память идут из WS-прогресса рендера, который в это
         окно не проброшен (JobWindow.tsx не хранит RenderProgress) — заводить
         под это отдельный стор не велено, поэтому сэмплы и память всегда
         прочерк, а кадр берём из самой задачи (current_frame). */}
      <div className="flex items-center justify-between bg-panel2 border border-white/10
                      rounded-[10px] px-3.5 py-2.5 text-[13px] tabular-nums shrink-0">
        <span className="flex items-baseline gap-1.5 whitespace-nowrap">
          <span className="text-[10px] font-semibold tracking-[0.05em] uppercase text-dim">
            {t("frameLabel")}
          </span>
          <span className="font-bold">{job.current_frame ?? "—"}</span>
          <span className="text-[11px] text-dim">/ {job.frame_end}</span>
        </span>
        <span className="w-px h-3.5 bg-white/10 shrink-0" />
        <span className="flex items-baseline gap-1.5 whitespace-nowrap">
          <span className="text-[10px] font-semibold tracking-[0.05em] uppercase text-dim">
            {t("samplesLabel")}
          </span>
          <span className="font-bold text-dim">—</span>
        </span>
        <span className="w-px h-3.5 bg-white/10 shrink-0" />
        <span className="flex items-baseline gap-1.5 whitespace-nowrap">
          <span className="text-[10px] font-semibold tracking-[0.05em] uppercase text-dim">
            {t("memLabel")}
          </span>
          <span className="font-bold text-dim">—</span>
        </span>
      </div>

      {(job.avg_frame_seconds != null || (eta != null && eta > 0) || workers.length > 0
        || job.status === "RENDERING" || job.frames_awaiting_delivery > 0) && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs shrink-0">
          {job.avg_frame_seconds != null && (
            <span className="text-dim">
              {t("avgShort")} <b className="text-hi font-semibold">{formatDurationShort(job.avg_frame_seconds)}</b>
            </span>
          )}
          {eta != null && eta > 0 && job.status !== "DONE" && (
            <span className="text-dim">
              {t("etaShort")} <b className="text-hi font-semibold">~ {formatDurationShort(eta)}</b>
            </span>
          )}
          {(workers.length > 0 || job.status === "RENDERING") && <WorkerAvatars workers={workers} />}
          {job.frames_awaiting_delivery > 0 && (
            <span className="text-dim">↑ {job.frames_awaiting_delivery} {t("awaitingDelivery")}</span>
          )}
        </div>
      )}

      <div className="flex flex-col gap-2 shrink-0">
        <SectionLabel>{t("frameMapSection")}</SectionLabel>
        <FrameMap key={selectionScope} frames={frames} frameStart={job.frame_start} frameEnd={job.frame_end}
                  selectedFrame={pinnedFrame}
                  onHoverFrame={(frame) => setHover(frame == null ? null : selectFrame(frame))}
                  onPickFrame={(frame) => setPinned(frame === pinnedFrame ? null : selectFrame(frame))}
                  frameTitle={(frame) => frameDetailTitle(frameInfo(frame), net, job.owner_id)} />
        <FrameDetails frame={selectedInfo} net={net} ownerId={job.owner_id} pinned={selected != null && selected === pinnedFrame} />
      </div>

      <div className="flex flex-col gap-2 flex-1 min-h-[120px]">
        <div className="flex items-center gap-2">
          <SectionLabel>{t("logThisPc")}</SectionLabel>
          <div className="flex-1" />
          <button onClick={openWholeLog} disabled={!logPath}
                  className="text-xs font-semibold text-accent hover:text-soft
                             hover:underline disabled:text-dim disabled:no-underline
                             disabled:cursor-not-allowed">
            {t("wholeLog")}
          </button>
        </div>
        {hasRemoteWorkers && (
          <div className="text-xs text-dim">{t("logRemoteUnavailable")}</div>
        )}
        <pre ref={logRef}
             onScroll={(e) => {
               const el = e.currentTarget;
               stickToTail.current = isNearBottom(el.scrollTop, el.clientHeight, el.scrollHeight);
             }}
             className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden bg-panel2
                        border border-white/10 rounded-[10px] px-3 py-2.5 text-[11px]
                        text-dim font-mono leading-relaxed whitespace-pre-wrap
                        [overflow-wrap:anywhere]">
          {log || "…"}
        </pre>
      </div>
    </div>
  );
}
