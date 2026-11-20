import type { KeyboardEvent, MouseEvent } from "react";

/**
 * Современный переключатель-свитч с крупной зоной нажатия (весь бейдж «трек +
 * подпись + паддинг» кликабелен — не промахнёшься в крошечный чекбокс) и
 * встроенным stopPropagation, чтобы клик по нему не проваливался в карточку
 * задачи. Доступный: role="switch", клавиши Space/Enter, видимый фокус.
 *
 * tone: "accent" (бренд, по умолчанию — «выполнять») или "ok" (зелёный —
 * рендер-состояние узла). size: "sm" в карточке, "md" в панелях/шапке.
 */
export default function Toggle({
  checked, onChange, label, size = "sm", tone = "accent", disabled = false,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  size?: "sm" | "md";
  tone?: "accent" | "ok";
  disabled?: boolean;
}) {
  const toggle = (e: MouseEvent | KeyboardEvent) => {
    e.stopPropagation();
    if (disabled) return;
    onChange(!checked);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggle(e); }
  };
  const d = size === "md"
    ? { track: "w-11 h-6", knob: "w-5 h-5", on: "translate-x-5", text: "text-sm" }
    : { track: "w-9 h-5", knob: "w-4 h-4", on: "translate-x-4", text: "text-xs" };
  const onColor = tone === "ok" ? "bg-ok" : "bg-accent";
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label}
            disabled={disabled}
            onClick={toggle} onKeyDown={onKey}
            className={`group inline-flex items-center gap-2 rounded-md px-2 py-1.5 -my-0.5
                        select-none transition-colors hover:bg-panel2 focus:outline-none
                        focus-visible:ring-2 focus-visible:ring-accent/60
                        disabled:opacity-40 disabled:cursor-not-allowed
                        disabled:hover:bg-transparent ${d.text}`}>
      <span className={`relative inline-block shrink-0 ${d.track} rounded-full
                        transition-colors ${checked ? onColor : "bg-border"}`}>
        <span className={`absolute top-0.5 left-0.5 ${d.knob} rounded-full bg-white
                          shadow transition-transform duration-200 ease-out
                          ${checked ? d.on : "translate-x-0"}`} />
      </span>
      <span className={checked ? "text-gray-200" : "text-dim"}>{label}</span>
    </button>
  );
}
