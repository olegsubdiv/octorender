import { useEffect, useState } from "react";
import type { FrameInfo, NetContext } from "../../types";
import { t } from "../../strings";
import { frameRows, frameStatusLabel } from "./frame-details";

export default function FrameDetails({ frame, net, pinned, ownerId }: {
  frame: FrameInfo | null; net: NetContext | null; pinned: boolean; ownerId?: string | null;
}) {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    setNow(Date.now() / 1000);
    if (frame?.status !== "RENDERING") return;
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [frame?.frame, frame?.status, frame?.started_at]);

  return (
    <div className="rounded-lg border border-white/10 bg-panel2 px-3 py-2 text-[11px]">
      {frame ? <>
        <div className="flex flex-wrap gap-x-2 gap-y-1 mb-1.5 text-hi">
          <b>{t("frameLabelSingle").replace("{n}", String(frame.frame))}</b>
          <span>{frameStatusLabel(frame.status)}</span>
          {pinned && <span className="text-dim">· {t("pinnedLabel")}</span>}
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
          {frameRows(frame, net, ownerId, now).map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-dim">{label}</dt>
              <dd className="text-mid text-right tabular-nums break-words min-w-0">{value}</dd>
            </div>
          ))}
        </dl>
      </> : <span className="text-dim">{t("frameInfoHint")}</span>}
    </div>
  );
}
