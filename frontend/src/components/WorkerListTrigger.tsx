import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { t } from "../strings";
import type { WorkerRef } from "../types";
import NodeDot from "./NodeDot";

/** Hover, фокус и нажатие открывают один и тот же доступный с клавиатуры список. */
export default function WorkerListTrigger({ workers, label, children, className = "" }: {
  workers: WorkerRef[]; label: string; children: ReactNode; className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ left: 8, top: 8 });
  const anchor = useRef<HTMLButtonElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const id = useId();
  const cancelClose = () => clearTimeout(timer.current);
  const show = () => { cancelClose(); setOpen(true); };
  const closeLater = () => {
    cancelClose();
    timer.current = setTimeout(() => setOpen(false), 220);
  };
  useEffect(() => () => clearTimeout(timer.current), []);
  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      if (!anchor.current || !popup.current) return;
      const a = anchor.current.getBoundingClientRect();
      const p = popup.current.getBoundingClientRect();
      const below = a.bottom + 8;
      const top = below + p.height <= window.innerHeight - 8 ? below : a.top - p.height - 8;
      setPos({ left: Math.max(8, Math.min(a.left, window.innerWidth - p.width - 8)),
        top: Math.max(8, Math.min(top, window.innerHeight - p.height - 8)) });
    };
    place();
    const observer = new ResizeObserver(place);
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
      if (!anchor.current?.contains(e.target as Node) && !popup.current?.contains(e.target as Node)) {
        setOpen(false);
      }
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
  return <>
    <button ref={anchor} type="button" className={className} aria-label={label}
      aria-expanded={open} aria-controls={open ? id : undefined}
      onMouseEnter={show} onMouseLeave={closeLater} onFocus={show}
      onBlur={(e) => { if (!popup.current?.contains(e.relatedTarget as Node)) closeLater(); }}
      onPointerDown={(e) => e.stopPropagation()}
      onPointerMove={(e) => e.stopPropagation()}
      onClick={(e) => { e.stopPropagation(); cancelClose(); setOpen(true); }}>
      {children}
    </button>
    {open && createPortal(<div ref={popup} id={id} role="region" aria-label={label}
      onMouseEnter={cancelClose} onMouseLeave={closeLater}
      onPointerDown={(e) => e.stopPropagation()}
      onPointerMove={(e) => e.stopPropagation()}
      onPointerUp={(e) => e.stopPropagation()}
      onPointerCancel={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
      className="fixed z-[100] rounded-xl border border-white/15 bg-[#1c1a21] shadow-xl p-3 text-left"
      style={{ ...pos, width: "min(300px, calc(100vw - 16px))", maxHeight: "calc(100vh - 16px)", overflowY: "auto" }}>
      <div className="text-xs font-semibold text-hi mb-2">{label}</div>
      {workers.length === 0 ? <div className="text-xs text-dim">{t("workerListEmpty")}</div>
        : <div className="flex flex-col gap-2.5">{workers.map((worker) => <div key={worker.node_id} className="flex gap-2 items-start">
          <span className="pt-1"><NodeDot nodeId={worker.node_id} name={worker.name} isSelf={worker.isSelf} online={worker.online} /></span>
          <div className="min-w-0 flex-1">
            <div className="text-xs text-hi break-words">{worker.name}{worker.isSelf && <span className="text-dim"> · {t("thisPcSuffix")}</span>}</div>
            <div className="text-[11px] text-dim">{t(!worker.online ? "workerOffline" : worker.phase === "incompatible" ? "workerListIncompatible"
              : worker.phase === "preparing" ? "workerListPreparing" : worker.phase === "rendering" || !worker.phase ? "workerRendering" : "workerReady")}
              {worker.frame != null && <> · {t("frameLabelShort")} {worker.frame}</>}
            </div>
          </div>
        </div>)}</div>}
    </div>, document.body)}
  </>;
}
