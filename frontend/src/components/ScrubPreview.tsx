import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { t } from "../strings";
import { scrubPopupPosition, scrubRetryDelay } from "../scrub";

const WIDTH = 224;
const PLACEHOLDER =
  "radial-gradient(120% 90% at 30% 20%,#3a3644 0%,#211f27 55%,#161419 100%)";

/** Портал не обрезается карточкой и не перехватывает мышь. */
export default function ScrubPreview({ card, x, frame, index, total, jobId }: {
  card: HTMLElement;
  x: number;
  frame: number;
  index: number;
  total: number;
  jobId: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [imageState, setImageState] = useState<"loading" | "ready" | "unavailable">("loading");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (imageState !== "unavailable") return;
    const delay = scrubRetryDelay(attempt);
    if (delay == null) return;
    const timer = window.setTimeout(() => {
      setAttempt((value) => value + 1);
      setImageState("loading");
    }, delay);
    return () => window.clearTimeout(timer);
  }, [imageState, attempt]);
  const [pos, setPos] = useState<ReturnType<typeof scrubPopupPosition> | null>(null);
  useLayoutEffect(() => {
    const place = () => {
      if (!ref.current) return;
      const r = card.getBoundingClientRect();
      const popup = ref.current.getBoundingClientRect();
      setPos(scrubPopupPosition(r, x, popup.width, popup.height, window.innerWidth, window.innerHeight));
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [card, x]);

  return createPortal(
    <div ref={ref} role="tooltip" style={{
      position: "fixed", left: pos?.left ?? 0, top: pos?.top ?? 0,
      width: `min(${WIDTH}px, calc(100vw - 16px))`,
      maxHeight: "calc(100vh - 16px)", overflow: "hidden",
      visibility: pos ? "visible" : "hidden",
      zIndex: 30, pointerEvents: "none",
      filter: "drop-shadow(0 14px 30px rgba(0,0,0,0.55))",
    }}>
      <div className="bg-panel" style={{
        borderRadius: 12, border: "1px solid rgba(255,255,255,0.13)", overflow: "hidden",
      }}>
        <div style={{ position: "relative", aspectRatio: "16 / 9", background: PLACEHOLDER }}>
          {imageState !== "unavailable" && (
            <img key={`${jobId}:${frame}:${attempt}`}
                 src={`${api.frameThumbUrl(jobId, frame)}?retry=${attempt}`} alt=""
                 onLoad={() => setImageState("ready")}
                 onError={() => setImageState("unavailable")}
                 style={{ width: "100%", height: "100%", objectFit: "contain", display: "block",
                          visibility: imageState === "ready" ? "visible" : "hidden" }} />
          )}
          {imageState !== "ready" && (
            <div className="text-dim" style={{ position: "absolute", inset: "10px 12px 32px",
              display: "flex", alignItems: "center", justifyContent: "center",
              textAlign: "center", fontSize: 11, lineHeight: 1.35 }}>
              {t(imageState === "loading" ? "scrubLoading" : "scrubUnavailable")}
            </div>
          )}
          <span className="text-hi tabular-nums" style={{
            position: "absolute", left: 8, bottom: 8, fontSize: 10.5,
            background: "rgba(13,12,15,0.75)", padding: "2px 7px", borderRadius: 5,
          }}>
            {t("frameLabelShort")} {frame} / {total}
          </span>
        </div>
        <div style={{ display: "flex", gap: 3, padding: "7px 8px" }}>
          {Array.from({ length: 10 }, (_, i) => (
            <span key={i} style={{
              flex: 1, height: 3, borderRadius: 2,
              background: i === index ? "var(--color-accent)" : "rgba(255,255,255,0.14)",
            }} />
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}
