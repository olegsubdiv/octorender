import type { ReactNode } from "react";

export default function StatTile({ label, value, suffix, pct, tone = "accent" }: {
  label: string; value: ReactNode; suffix?: string;
  pct?: number; tone?: "accent" | "ok";
}) {
  return (
    <div className="flex flex-col gap-1.5 px-4 py-3.5 rounded-[12px] bg-white/[0.03]">
      <span className="text-[10.5px] font-semibold tracking-[0.09em] uppercase text-dim">
        {label}
      </span>
      {/* block + truncate: значение всегда в ОДНУ строку — длинный текст
          («ожидание…») не переносится и не двигает полоску прогресса ниже
          (запрос 2026-09-21) */}
      <span className="block truncate text-[26px] leading-tight font-bold tabular-nums">
        {value}
        {suffix != null && (
          <span className="text-[15px] text-dim font-medium"> {suffix}</span>
        )}
      </span>
      {/* высота полоски резервируется всегда — плитки в ряду не пляшут */}
      <div className="h-[3px] rounded-sm overflow-hidden bg-white/5">
        {pct != null && (
          <div className={`h-full ${tone === "ok" ? "bg-ok" : "bg-accent"}`}
               style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
        )}
      </div>
    </div>
  );
}
