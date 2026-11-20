import type { RefObject } from "react";
import { basename, formatDateTime, jobFinishedAt, progressPct } from "../../format";
import { t } from "../../strings";
import type { FrameInfo, Job } from "../../types";
import StatusBadge from "../ui/StatusBadge";
import { useMarquee } from "./use-marquee";

// Заливка прогресса — тот же выбор цвета, что и в JobCard: активная задача
// получает фирменный градиент, готовая — зелёная, остальные — нейтральная.
const barTone = (status: Job["status"]) =>
  status === "DONE" ? "bg-ok"
    : status === "RENDERING" ? "bg-gradient-to-r from-accent2 to-accent"
    : "bg-white/20";

export default function JobWindowHeader({ job, isForeign, onClose, ownerName, closeRef, bundle, frames }: {
  job: Job; isForeign: boolean;
  // anchor — DOM-узел кнопки-триггера: JobWindow.requestClose якорит к нему
  // поповер «Закрыть без сохранения?» (Task 12 round 2 — якорь размером с
  // весь модальный блок геометрически ломался, поповер уезжал за экран)
  onClose: (anchor?: HTMLElement) => void;
  ownerName?: string | null;
  // тот же крестик служит фолбэк-якорем для клика по оверлею (у него самого
  // нет маленького DOM-узла для позиционирования) — JobWindow держит на него
  // ref снаружи
  closeRef?: RefObject<HTMLButtonElement | null>;
  // Task 8 (этап B): бейдж «звено k/n» связки (макет 352) — сигнатура Task 10
  // была job/isForeign/onClose без net, добавляется аддитивно и опционально:
  // JobWindow передаёт его только когда bundleIndex(...).n >= 2.
  bundle?: { k: number; n: number };
  // B39: кадры задачи (их уже опрашивает JobWindow) — из них считается
  // время завершения; отдельного поля у задачи нет.
  frames: FrameInfo[];
}) {
  const pct = progressPct(job);
  const finishedAt = job.status === "DONE" ? jobFinishedAt(frames) : null;
  // Базовая сигнатура зафиксирована в брифе Task 10 (job/isForeign/onClose,
  // без net) — ownerName добавлен аддитивно поверх неё: JobWindow.tsx знает
  // net и сам ищет имя по net.peers (как ownerNameOf в QueueView.tsx),
  // здесь же остаётся только фолбэк на обрезанный owner_id, если найти
  // имя не удалось (узел уже не в списке пиров).
  const ownerShort = job.owner_id ? job.owner_id.slice(0, 8) : "";
  const name = basename(job.blend_path);
  const marquee = useMarquee(name);

  return (
    <div className="px-[22px] pt-4 pb-3.5 border-b border-white/10 bg-panel
                    flex flex-col gap-2.5 shrink-0">
      {/* Пятый элемент — бейдж связки (макет 352), рендерится только когда
          задача реально в связке из 2+ живых участников */}
      <div className="flex items-center gap-2.5">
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
        <span ref={marquee.outerRef}
              className="text-[17px] font-bold whitespace-nowrap overflow-hidden min-w-0">
          <span className={marquee.overflowing ? "marquee-track" : ""}
                style={marquee.overflowing
                  ? { "--marquee-duration": `${Math.max(10, Math.round(name.length / 3))}s` } as React.CSSProperties
                  : undefined}>
            {/* innerRef is nested a level deeper than the copy wrapper on
                purpose: .marquee-track > span carries the 48px gap padding,
                and that padding must not land on the measured node itself —
                otherwise offsetWidth would include it and re-measurements
                while marquee is active would need ~48px of extra container
                width before overflowing could flip back to false. */}
            <span><span ref={marquee.innerRef}>{name}</span></span>
            {marquee.overflowing && <span aria-hidden>{name}</span>}
          </span>
        </span>
        {job.scene && (
          <span className="text-xs text-dim bg-white/5 px-2 py-0.5 rounded-md shrink-0">
            {job.scene}
          </span>
        )}
        <StatusBadge status={job.status} />
        <div className="flex-1" />
        <button ref={closeRef} onClick={(e) => onClose(e.currentTarget)} title={t("close")} aria-label={t("close")}
                className="w-[30px] h-[30px] rounded-lg flex items-center justify-center shrink-0
                           text-dim hover:text-hi hover:bg-white/5 transition">
          <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
            <path d="M2 2l8 8M10 2l-8 8" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
          </svg>
        </button>
      </div>
      {/* B39: добавлено · завершено · владелец */}
      <div className="flex items-center gap-4 text-[11.5px] text-dim tabular-nums">
        <span>{t("addedAtLabel")} {formatDateTime(job.created_at)}</span>
        {finishedAt != null && <span>{t("finishedAtLabel")} {formatDateTime(finishedAt)}</span>}
        <span>{t("ownerLabel")}: {isForeign ? (ownerName ?? ownerShort) : t("thisPcSuffix")}</span>
      </div>
      <div className="flex items-center gap-3.5">
        <div className="flex-1 h-1.5 rounded-[3px] bg-white/5 overflow-hidden">
          <div className={`h-full rounded-[3px] transition-all ${barTone(job.status)}`}
               style={{ width: `${pct}%` }} />
        </div>
        <span className="text-[12.5px] text-hi tabular-nums shrink-0">
          {job.frames_done} / {job.frames_total} {t("frames")}
        </span>
        <span className="text-[13px] font-bold tabular-nums shrink-0 text-mid">{pct}%</span>
      </div>
      {isForeign && (
        <div className="flex items-center gap-2.5 bg-white/[0.04] border border-white/10
                        rounded-[10px] px-3.5 py-2 text-[13px] text-mid">
          <svg width="13" height="14" viewBox="0 0 13 14" fill="none" className="shrink-0">
            <rect x="2" y="6" width="9" height="6.5" rx="1.5" stroke="currentColor" strokeWidth="1.3" />
            <path d="M4.2 6V4.2a2.3 2.3 0 0 1 4.6 0V6" stroke="currentColor" strokeWidth="1.3" />
          </svg>
          {t("jobWindowReadOnly").replace("{owner}", ownerName ?? ownerShort)}
        </div>
      )}
    </div>
  );
}
