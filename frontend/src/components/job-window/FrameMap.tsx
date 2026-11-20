import { useState } from "react";
import type { FrameInfo } from "../../types";
import { t } from "../../strings";
import { buildSegments, FRAME_MAP_MAX_CELLS, segmentTitle } from "./frame-map";

// Токены темы из index.css (@theme): bg-ok/bg-accent/bg-err/bg-panel2 —
// те же цвета, что уже использует старая по-кадровая карта в JobEditModal.
// DONE — приглушённый (/60), чтобы не спорить по яркости с RENDERING/FAILED.
const COLOR: Record<string, string> = {
  DONE: "bg-ok/60",
  RENDERING: "bg-accent",
  FAILED: "bg-err",
  PENDING: "bg-panel2",
};

export default function FrameMap({ frames, frameStart, frameEnd, selectedFrame, onHoverFrame, onPickFrame, frameTitle }: {
  frames: FrameInfo[]; frameStart: number; frameEnd: number;
  // Metadata may select any single frame; the monitor filters image previews to DONE.
  selectedFrame?: number | null;
  onHoverFrame?: (frame: number | null) => void;
  onPickFrame?: (frame: number) => void;
  frameTitle?: (frame: number) => string;
}) {
  const [expanded, setExpanded] = useState<{ from: number; to: number } | null>(null);
  const segs = buildSegments(frames, frameStart, frameEnd, FRAME_MAP_MAX_CELLS);
  const detail = expanded
    ? buildSegments(frames, expanded.from, expanded.to, FRAME_MAP_MAX_CELLS)
    : null;
  const aggregated = frameEnd - frameStart + 1 > FRAME_MAP_MAX_CELLS;
  const show = detail ?? segs;

  return (
    <div className="flex flex-col gap-2">
      {aggregated && (
        <div className="flex items-center gap-2 text-[11px] text-dim">
          {expanded
            ? <button onClick={() => setExpanded(null)} className="text-accent">
                {t("frameMapBackToFull")}
              </button>
            : <span>{t("frameMapCollapsed")}: {frameEnd - frameStart + 1} {t("frames")}</span>}
        </div>
      )}
      <div className="grid gap-[3px]"
           style={{ gridTemplateColumns: `repeat(auto-fill, minmax(9px, 1fr))` }}
           onPointerLeave={() => onHoverFrame?.(null)}>
        {show.map((s) => {
          const single = s.from === s.to;
          const pickable = single && !!onPickFrame;
          const expandable = aggregated && !expanded && s.from !== s.to;
          return (
            <button type="button" key={`${s.from}-${s.to}`}
                 title={single && frameTitle ? frameTitle(s.from) : segmentTitle(s)}
                 aria-pressed={single ? s.from === selectedFrame : undefined}
                 onPointerEnter={() => onHoverFrame?.(single ? s.from : null)}
                 onFocus={() => onHoverFrame?.(single ? s.from : null)}
                 onBlur={() => onHoverFrame?.(null)}
                 onClick={() => {
                   if (pickable) { onPickFrame?.(s.from); return; }
                   if (expandable) setExpanded({ from: s.from, to: s.to });
                 }}
                 className={`aspect-square rounded-[3px] focus-visible:outline-2 focus-visible:outline-accent ${COLOR[s.dominant] ?? "bg-panel2"} ${
                   pickable || expandable || (s.from === s.to && s.from === selectedFrame) ? "cursor-pointer" : "cursor-default"
                 }${s.from === s.to && s.from === selectedFrame ? " ring-2 ring-accent" : ""}`} />
          );
        })}
      </div>
    </div>
  );
}
