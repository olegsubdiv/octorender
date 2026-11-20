import type { ReactNode } from "react";

export default function Card({ className = "", children }: {
  className?: string; children: ReactNode;
}) {
  return (
    <div className={`rounded-[14px] bg-panel border border-border ${className}`}>
      {children}
    </div>
  );
}
