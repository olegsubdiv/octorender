import { useState } from "react";
import { api } from "../api";
import { native } from "../native";
import { t } from "../strings";

export default function OpenOutputFolderButton({ jobId, onError }: {
  jobId: string; onError: (error: Error) => void;
}) {
  const [busy, setBusy] = useState(false);
  return <button type="button" disabled={busy}
    onPointerDown={(e) => e.stopPropagation()} onPointerMove={(e) => e.stopPropagation()}
    onPointerUp={(e) => e.stopPropagation()}
    onClick={async (e) => {
      e.stopPropagation();
      if (busy) return;
      setBusy(true);
      try {
        // Тот же путь, что в окне задачи: с раскрытыми токенами и проверкой существования на этом ПК.
        const paths = await api.jobPaths(jobId);
        if (!paths.output_dir) throw new Error(t("outputFolderUnavailable"));
        await native()?.open_path(paths.output_dir);
      } catch (error) {
        onError(error instanceof Error ? error : new Error(String(error)));
      } finally {
        setBusy(false);
      }
    }}
    className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-dim
      shrink-0 hover:text-hi hover:bg-white/5 transition disabled:opacity-40 disabled:cursor-wait">
    <svg aria-hidden width="14" height="14" viewBox="0 0 16 16" fill="none">
      <path d="M2 4a1 1 0 0 1 1-1h3l1.5 1.5H13a1 1 0 0 1 1 1V12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1Z"
        stroke="currentColor" strokeWidth="1.2" strokeLinejoin="round" />
    </svg>
    {t("openFolder")}
  </button>;
}
