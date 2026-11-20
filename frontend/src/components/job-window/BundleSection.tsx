import { t } from "../../strings";
import type { Job } from "../../types";
import { bundleMemberLabel } from "./bundle";
import SectionLabel from "../ui/SectionLabel";
import StatusBadge from "../ui/StatusBadge";

const card = "border border-white/10 rounded-[14px] bg-panel2 px-[18px] py-4 flex flex-col gap-2.5";

export default function BundleSection({ job, members, onOpenJob }: {
  job: Job;
  // Живые участники связки, включая саму задачу — уже отсортированы
  // bundleMembers (JobWindow); здесь используются как есть, порядок задаёт
  // нумерацию бейджа в шапке (спека, п.5).
  members: Job[];
  // «открыть →» переключает окно на клон. Второй параметр — DOM-узел самой
  // ссылки: JobWindow (round 2 ревью, Critical) якорит к нему ConfirmPopover
  // «Открыть другую задачу?», если текущая форма грязная — без него нечего
  // было бы передать в ConfirmPopover.anchor.
  onOpenJob: (id: string, anchor: HTMLElement) => void;
}) {
  // Одиночная задача (bundle_id ещё не назначен либо клонов не осталось) —
  // секции нет вовсе, а не пустой список из одного элемента (макет 634-654
  // подписан «СВЯЗКА · N ЗАДАЧИ», N=1 бессмысленно).
  if (members.length < 2) return null;

  const asInFile = t("bundleAsInFile");

  return (
    <section className={card}>
      <div className="flex items-center gap-2.5">
        <SectionLabel count={members.length}>{t("bundleSection")}</SectionLabel>
        <div className="flex-1" />
        <span className="text-xs text-dim">{t("bundleHint")}</span>
      </div>
      <div className="flex flex-col gap-1.5">
        {members.map((m) => {
          const isCurrent = m.id === job.id;
          return (
            <div key={m.id}
                 className={`flex items-center gap-2.5 px-3 py-2 rounded-[10px] border ${
                   isCurrent ? "bg-accent/10 border-accent/25" : "border-white/10"}`}>
              <span className={`w-[7px] h-[7px] rounded-full shrink-0 ${
                isCurrent ? "bg-accent" : "bg-white/25"}`} />
              <span className="text-[13px] font-semibold text-hi whitespace-nowrap">
                {bundleMemberLabel(m, asInFile)}
              </span>
              <StatusBadge status={m.status} />
              <span className="text-xs text-dim whitespace-nowrap">
                {m.frames_done} / {m.frames_total} {t("frames")}
              </span>
              <div className="flex-1" />
              {isCurrent ? (
                <span className="text-[10.5px] font-bold tracking-[0.08em] uppercase text-soft shrink-0">
                  {t("bundleThisJob")}
                </span>
              ) : (
                <span onClick={(e) => onOpenJob(m.id, e.currentTarget)}
                      className="text-xs font-semibold text-accent hover:text-soft cursor-pointer shrink-0">
                  {t("bundleOpenLink")}
                </span>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
