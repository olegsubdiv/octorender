import { nodeColor } from "../net-ui";

export default function NodeDot({ nodeId, name, isSelf = false, online = true }: {
  nodeId: string; name: string; isSelf?: boolean; online?: boolean;
}) {
  return (
    <span title={name}
          className={`inline-block w-2.5 h-2.5 rounded-full shrink-0 ${
            isSelf ? "ring-2 ring-white/70 ring-offset-1 ring-offset-panel" : ""} ${
            online ? "" : "opacity-40"}`}
          style={{ backgroundColor: nodeColor(nodeId) }} />
  );
}
