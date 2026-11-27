import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { t } from "../strings";
import { warningHintKey } from "../warning-hints";
import { warningsTitleKey } from "../force-network";
import type { Job } from "../types";

/** Короткая метка режима видна сразу, причины и переключатель открываются при наведении. */
export default function JobWarnings({ job, canChange, onError }: {
  job: Job; canChange: boolean; onError: (error: Error) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pos, setPos] = useState({ left: 8, top: 8, maxHeight: 420 });
  const anchor = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const id = useId();
  const cancelClose = () => clearTimeout(timer.current);
  const show = () => { cancelClose(); setOpen(true); };
  const closeLater = () => {
    cancelClose();
    timer.current = setTimeout(() => setOpen(false), 180);
  };
  useEffect(() => () => clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      if (!anchor.current || !popup.current) return;
      const a = anchor.current.getBoundingClientRect();
      const p = popup.current.getBoundingClientRect();
      const belowSpace = Math.max(0, window.innerHeight - a.bottom - 16);
      const aboveSpace = Math.max(0, a.top - 16);
      const above = belowSpace < Math.min(popup.current.scrollHeight, 420) && aboveSpace > belowSpace;
      const maxHeight = Math.min(420, above ? aboveSpace : belowSpace);
      // Длинная подсказка прокручивается на свободной стороне, не перекрывая саму галочку.
      setPos({ left: Math.max(8, Math.min(a.left, window.innerWidth - p.width - 8)),
        top: Math.max(8, above ? a.top - Math.min(p.height, maxHeight) - 8 : a.bottom + 8), maxHeight });
    };
    place();
    const observer = new ResizeObserver(place);
    if (anchor.current) observer.observe(anchor.current);
    if (popup.current) observer.observe(popup.current);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const outside = (e: PointerEvent) => {
      if (!anchor.current?.contains(e.target as Node) && !popup.current?.contains(e.target as Node)) setOpen(false);
    };
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); setOpen(false); }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", key, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", key, true);
    };
  }, [open]);

  if (!job.warnings.length) return null;
  const checked = job.force_network;
  const showCheckbox = open && canChange;
  return <>
    <button ref={anchor} type="button" role={canChange ? "checkbox" : undefined}
      aria-checked={canChange ? checked : undefined}
      aria-label={canChange ? t("forceNetworkLabel") : t(warningsTitleKey(job))}
      aria-describedby={open ? id : undefined} aria-disabled={busy || undefined} aria-busy={busy || undefined}
      onMouseEnter={show} onMouseLeave={closeLater} onFocus={show} onBlur={closeLater}
      onPointerDown={(e) => e.stopPropagation()} onPointerMove={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        show();
        if (!canChange || busy) return;
        setBusy(true);
        api.patchJob(job.id, { force_network: !checked }).catch(onError).finally(() => setBusy(false));
      }}
      className={`self-center shrink-0 h-7 min-w-7 rounded-lg border inline-flex items-center justify-center gap-1
        transition focus-visible:outline-2 focus-visible:outline-accent ${checked
          ? "border-transparent px-1 text-ok hover:bg-white/5"
          : "border-err/30 bg-err/10 pl-1.5 pr-2 text-err hover:bg-err/20"}
        ${canChange ? "" : "cursor-help"} ${busy ? "opacity-50" : ""}`}>
      <span className="inline-grid shrink-0 place-items-center">
        <svg aria-hidden width="16" height="16" viewBox="0 0 20 20" fill="none"
          className={`col-start-1 row-start-1 transition-opacity ${showCheckbox ? "opacity-0" : "opacity-100"}`}>
          <path d="M8.5 3.3a1.7 1.7 0 0 1 3 0l6.3 11.5a1.7 1.7 0 0 1-1.5 2.5H3.7a1.7 1.7 0 0 1-1.5-2.5Z"
            stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
          <path d="M10 7v4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          <circle cx="10" cy="14" r=".9" fill="currentColor" />
        </svg>
        <svg aria-hidden width="16" height="16" viewBox="0 0 20 20" fill="none"
          className={`col-start-1 row-start-1 transition-opacity ${showCheckbox ? "opacity-100" : "opacity-0"}`}>
          <rect x="2.5" y="2.5" width="15" height="15" rx="4" stroke="currentColor" strokeWidth="1.3" />
          {checked && <path d="m6 10 2.6 2.7L14 7" stroke="currentColor" strokeWidth="1.6"
            strokeLinecap="round" strokeLinejoin="round" />}
        </svg>
      </span>
      {!checked && <span className="whitespace-nowrap text-[11px] font-semibold leading-none">{t("localOnly")}</span>}
    </button>
    {open && createPortal(<div ref={popup} id={id} role="tooltip"
      onMouseEnter={cancelClose} onMouseLeave={closeLater}
      onPointerDown={(e) => e.stopPropagation()} onPointerMove={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()} onClick={(e) => e.stopPropagation()}
      className="fixed z-[100] rounded-xl border border-white/10 bg-[#1c1a21] shadow-xl p-3.5 text-left"
      style={{ ...pos, width: "min(360px, calc(100vw - 16px))", overflowY: "auto" }}>
      <div className={`text-xs font-semibold mb-2 ${checked ? "text-ok" : "text-err"}`}>{t(warningsTitleKey(job))}</div>
      {canChange && <div className="border-b border-white/10 mb-3 pb-2.5 text-xs text-mid">
        {t(checked ? "forceNetworkDisableHint" : "forceNetworkClickHint")}
      </div>}
      <div className="flex flex-col gap-3">{job.warnings.map((warning, i) => {
        const hint = warningHintKey(warning);
        return <div key={i} className="text-xs break-words">
          <div className="text-mid">{warning}</div>
          {hint && <div className="text-dim mt-1 leading-relaxed">{t(hint)}</div>}
        </div>;
      })}</div>
    </div>, document.body)}
  </>;
}
