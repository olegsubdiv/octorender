import { t } from "../../strings";
import type { JobStatus } from "../../types";

const STYLE: Record<JobStatus, string> = {
  RENDERING: "text-accent bg-accent/10 border-accent/25",
  ANALYZING: "text-mid bg-white/5 border-white/10",
  QUEUED: "text-mid bg-white/5 border-white/10",
  DONE: "text-ok bg-ok/10 border-ok/25",
  ERROR: "text-err bg-err/10 border-err/25",
  CANCELED: "text-err bg-err/10 border-err/25",
};

export default function StatusBadge({ status }: { status: JobStatus }) {
  return (
    <span className={`text-[10.5px] font-bold tracking-[0.08em] px-2 py-1
                      rounded-[7px] border whitespace-nowrap ${STYLE[status]}`}>
      {status === "ANALYZING" ? t("analyzing") : status}
    </span>
  );
}
