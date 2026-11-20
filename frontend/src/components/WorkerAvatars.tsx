import { pluralRu } from "../net-ui";
import { t } from "../strings";
import type { WorkerRef } from "../types";
import WorkerListTrigger from "./WorkerListTrigger";
import NodeDot from "./NodeDot";

export default function WorkerAvatars({ workers }: { workers: WorkerRef[] }) {
  const forms = t("machineForms").split("|") as [string, string, string];
  const label = `${t("pulling")} ${workers.length} ${pluralRu(workers.length, forms)}`;
  return (
    <WorkerListTrigger workers={workers} label={label} className="inline-flex items-center gap-1.5 rounded focus-visible:outline-2 focus-visible:outline-accent">
      <span className="flex gap-1">
        {workers.map((w) => (
          <NodeDot key={w.node_id} nodeId={w.node_id} name={w.name}
                   isSelf={w.isSelf} online={w.online} />
        ))}
      </span>
      <span className="text-xs text-dim">
        {label}
      </span>
    </WorkerListTrigger>
  );
}
