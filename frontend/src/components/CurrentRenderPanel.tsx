import { useEffect, useState } from "react";
import { api } from "../api";
import { native } from "../native";
import { t } from "../strings";
import { basename, formatClock } from "../format";
import type { Job, NetContext, RenderProgress } from "../types";
import JobCard from "./JobCard";
import StatTile from "./ui/StatTile";

const folderOf = (p: string) => p.replace(/[\\/][^\\/]*$/, "");

/* каркас hero-секции: градиентный фон, оранжевая рамка, shimmer-кромка */
function Hero({ live, children }: { live: boolean; children: React.ReactNode }) {
  return (
    <section className="relative overflow-hidden rounded-[18px] p-6 flex flex-col gap-4
                        bg-gradient-to-b from-[#1b1720] to-[#17151b]
                        border border-accent/20">
      {live && (
        <div className="absolute top-0 left-0 right-0 h-0.5
                        bg-[linear-gradient(90deg,transparent,#ff9350_30%,#f0692f_70%,transparent)]
                        bg-[length:200%_100%] animate-[shimmer_3s_linear_infinite]" />
      )}
      {children}
    </section>
  );
}

function HeroTitle({ live, right }: { live: boolean; right?: string }) {
  return (
    <div className="flex items-center gap-2.5">
      <span className={`w-2 h-2 rounded-full ${live ? "bg-accent animate-pulse" : "bg-border"}`} />
      <span className="text-[11px] font-bold tracking-[0.12em] uppercase text-soft">
        {t("currentRender")}
      </span>
      {right && <span className="ml-auto text-xs text-dim">{right}</span>}
    </div>
  );
}

export default function CurrentRenderPanel({ job, progress, onOpen, onError, ownerName, net }: {
  job: Job | null; progress?: RenderProgress; onOpen: () => void;
  onError: (e: Error) => void; ownerName?: string | null; net?: NetContext;
}) {
  const [imgFailed, setImgFailed] = useState(false);
  useEffect(() => {
    setImgFailed(false);
  }, [job?.id, job?.frames_done]);

  if (!job) {
    return (
      <Hero live={false}>
        <HeroTitle live={false} />
        <div className="py-5 text-center text-sm text-dim">{t("idleRender")}</div>
      </Hero>
    );
  }

  if (job.local_phase) {
    return (
      <Hero live>
        <HeroTitle live />
        <div className="px-1 py-1">
          <div className="text-sm">
            {t("preparingLabel")} <span className="font-semibold">{basename(job.blend_path)}</span>
          </div>
          <div className="mt-1 text-sm text-dim">{job.local_phase}</div>
        </div>
      </Hero>
    );
  }

  const isExr = (job.file_format ?? "").toUpperCase().startsWith("OPEN_EXR");
  const cur = progress?.frame ?? job.current_frame;

  const openFile = () => {
    if (job.last_output_file) native()?.open_path(job.last_output_file).catch(onError);
  };
  const openFolder = () => {
    const p = job.last_output_file ?? job.output_path;
    if (p) native()?.open_path(folderOf(p)).catch(onError);
  };

  return (
    <Hero live>
      <HeroTitle live right={job.engine ?? undefined} />
      <div className="flex gap-6 items-stretch">
        <div className="w-[264px] shrink-0 aspect-video rounded-[12px] overflow-hidden relative
                        bg-[radial-gradient(120%_90%_at_30%_20%,#3a3644_0%,#211f27_55%,#161419_100%)]
                        border border-white/5 cursor-pointer flex items-center justify-center"
             onClick={openFile} title={job.last_output_file ?? ""}>
          {job.frames_done > 0 && !imgFailed ? (
            <img src={api.previewUrl(job.id, job.frames_done)} alt=""
                 className="w-full h-full object-contain"
                 onError={() => setImgFailed(true)} />
          ) : (
            <span className="text-xs text-dim px-3 text-center">
              {isExr ? t("previewExr") : t("noPreview")}
            </span>
          )}
          {job.frames_done > 0 && !imgFailed && (
            <span className="absolute left-2.5 bottom-2.5 text-[11px] text-mid
                             bg-bg/70 px-2 py-0.5 rounded-md">
              {t("frameLabelShort")} {job.frames_done} · {t("previewCaption")}
            </span>
          )}
        </div>
        <div className="flex-1 grid grid-cols-2 lg:grid-cols-4 gap-3 content-center">
          <StatTile label={t("frameLabel")} suffix={`/ ${job.frame_end}`}
                    value={cur != null ? cur : "—"}
                    pct={cur != null ? (cur / job.frame_end) * 100 : undefined} />
          <StatTile label={t("samplesLabel")} tone="ok"
                    suffix={progress ? `/ ${progress.total}` : undefined}
                    value={progress ? progress.sample
                      : <span className="text-xs text-dim font-normal whitespace-nowrap">{t("waitingData")}</span>}
                    pct={progress ? (progress.sample / progress.total) * 100 : undefined} />
          <StatTile label={t("frameEtaLabel")}
                    value={progress?.remaining_s != null
                      ? formatClock(progress.remaining_s)
                      : <span className="text-mid">—</span>} />
          <StatTile label={t("memLabel")}
                    value={progress?.mem ?? <span className="text-mid">—</span>} />
        </div>
      </div>
      <JobCard job={job} onOpen={onOpen} onError={onError} ownerName={ownerName} net={net} hero />
      {job.output_path && (
        <div className="flex items-center gap-2 text-xs text-dim">
          {t("outputLabel")}:
          <span className="font-mono text-mid truncate">{job.output_path}</span>
          <button onClick={openFolder}
                  className="ml-1 font-semibold text-accent hover:text-soft hover:underline">
            {t("openFolder")}
          </button>
        </div>
      )}
    </Hero>
  );
}
