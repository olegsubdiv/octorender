import { createPortal } from "react-dom";
import { t } from "../strings";
import { usePopoverPosition } from "./popover-place";

const WIDTH = 248;

/**
 * Обобщённый поповер подтверждения: позиционирование у якоря, портал в
 * document.body, закрытие по Escape и клику вне — логика 1:1 перенесена из
 * DeleteConfirmPopover.tsx (Task 12), который теперь тонкая обёртка над этим
 * компонентом с текущими текстами и danger. Любой другой поповер
 * подтверждения (например, «Закрыть без сохранения?» в JobWindow) использует
 * этот компонент напрямую вместо копирования логики.
 */
export default function ConfirmPopover({
  anchor, preferAbove, title, explanation, confirmLabel, danger = false, onCancel, onConfirm,
}: {
  anchor: HTMLElement;
  preferAbove: boolean;
  title: string;
  explanation: string;
  confirmLabel: string;
  danger?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const { ref, pos } = usePopoverPosition(anchor, preferAbove, WIDTH, onCancel);
  if (!pos) return null;

  const arrowStyle: React.CSSProperties = {
    left: pos.arrowLeft,
    ...(pos.above ? { bottom: -5 } : { top: -5 }),
    borderRight: pos.above ? "1px solid rgba(255,255,255,0.11)" : "none",
    borderBottom: pos.above ? "1px solid rgba(255,255,255,0.11)" : "none",
    borderLeft: pos.above ? "none" : "1px solid rgba(255,255,255,0.11)",
    borderTop: pos.above ? "none" : "1px solid rgba(255,255,255,0.11)",
  };

  // danger — красная кнопка (удаление, стили 1:1 из DeleteConfirmPopover);
  // иначе — акцентная кнопка на токене bg-accent/text-[#1a120b], том же, что
  // уже используют "Сохранить" и approve-кнопка карточки (JobCard.tsx) —
  // решительное, но не разрушительное подтверждение вроде «закрыть без сохранения»
  const confirmStyle: React.CSSProperties = danger
    ? { color: "#E37070", border: "1px solid rgba(224,82,82,0.35)", background: "rgba(224,82,82,0.14)" }
    : {};
  const confirmClassName = danger ? "" : "bg-accent text-[#1a120b] hover:brightness-110";

  return createPortal(
    <div
      ref={ref}
      role="dialog"
      aria-label={title}
      onClick={(e) => e.stopPropagation()}
      style={{
        position: "fixed", left: pos.left, top: pos.top, bottom: pos.bottom,
        width: WIDTH, zIndex: 40,
        background: "#1C1A21", border: "1px solid rgba(255,255,255,0.11)",
        borderRadius: 12, boxShadow: "0 16px 40px rgba(0,0,0,0.55)",
        padding: "14px 14px 12px",
      }}
    >
      <span aria-hidden
            style={{ position: "absolute", width: 10, height: 10, background: "#1C1A21",
                     transform: "rotate(45deg)", ...arrowStyle }} />
      <div style={{ display: "flex", flexDirection: "column", gap: 11 }}>
        <div style={{ fontSize: 13, fontWeight: 700 }}>{title}</div>
        <div className="text-dim" style={{ fontSize: 11.5, lineHeight: 1.45 }}>{explanation}</div>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <button onClick={onCancel}
                  className="text-mid hover:text-hi"
                  style={{ fontSize: 12, padding: "7px 12px", borderRadius: 9,
                           border: "1px solid rgba(255,255,255,0.09)", background: "transparent" }}
                  onMouseEnter={(e) => (e.currentTarget.style.borderColor = "rgba(255,255,255,0.18)")}
                  onMouseLeave={(e) => (e.currentTarget.style.borderColor = "rgba(255,255,255,0.09)")}>
            {t("cancel")}
          </button>
          <button onClick={onConfirm}
                  className={confirmClassName}
                  style={{ fontSize: 12, fontWeight: 700, padding: "7px 12px", borderRadius: 9,
                           ...confirmStyle }}
                  onMouseEnter={danger ? (e) => (e.currentTarget.style.background = "rgba(224,82,82,0.24)") : undefined}
                  onMouseLeave={danger ? (e) => (e.currentTarget.style.background = "rgba(224,82,82,0.14)") : undefined}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
