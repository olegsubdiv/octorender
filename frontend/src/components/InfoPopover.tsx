import { createPortal } from "react-dom";
import { usePopoverPosition } from "./popover-place";

const WIDTH = 300;

/** Информационный поповер без кнопок: заголовок + многоабзацный текст
 *  (\n\n в строке → whitespace-pre-line). Механика позиционирования и
 *  закрытия — общая с ConfirmPopover (popover-place.ts). */
export default function InfoPopover({ anchor, title, body, onClose }: {
  anchor: HTMLElement;
  title: string;
  body: string;
  onClose: () => void;
}) {
  const { ref, pos } = usePopoverPosition(anchor, false, WIDTH, onClose);
  if (!pos) return null;
  const arrowStyle: React.CSSProperties = {
    left: pos.arrowLeft,
    ...(pos.above ? { bottom: -5 } : { top: -5 }),
    borderRight: pos.above ? "1px solid rgba(255,255,255,0.11)" : "none",
    borderBottom: pos.above ? "1px solid rgba(255,255,255,0.11)" : "none",
    borderLeft: pos.above ? "none" : "1px solid rgba(255,255,255,0.11)",
    borderTop: pos.above ? "none" : "1px solid rgba(255,255,255,0.11)",
  };
  return createPortal(
    <div ref={ref} role="dialog" aria-label={title}
         onClick={(e) => e.stopPropagation()}
         style={{
           position: "fixed", left: pos.left, top: pos.top, bottom: pos.bottom,
           width: WIDTH, zIndex: 40,
           background: "#1C1A21", border: "1px solid rgba(255,255,255,0.11)",
           borderRadius: 12, boxShadow: "0 16px 40px rgba(0,0,0,0.55)",
           padding: "14px 14px 12px",
         }}>
      <span aria-hidden
            style={{ position: "absolute", width: 10, height: 10, background: "#1C1A21",
                     transform: "rotate(45deg)", ...arrowStyle }} />
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div style={{ fontSize: 13, fontWeight: 700 }}>{title}</div>
        <div className="text-dim whitespace-pre-line"
             style={{ fontSize: 11.5, lineHeight: 1.5 }}>{body}</div>
      </div>
    </div>,
    document.body,
  );
}
