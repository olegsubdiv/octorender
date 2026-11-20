import type { ReactNode } from "react";

export default function SectionLabel({ children, count }: {
  children: ReactNode; count?: number;
}) {
  return (
    <div className="flex items-center gap-2.5">
      <span className="text-[11px] font-bold tracking-[0.12em] uppercase text-dim">
        {children}
      </span>
      {count != null && (
        <span className="text-[11px] font-bold text-hi bg-white/5 px-2 py-0.5
                         rounded-[10px] tabular-nums">{count}</span>
      )}
    </div>
  );
}
