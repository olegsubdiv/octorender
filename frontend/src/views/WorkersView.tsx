import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { t } from "../strings";
import { parsePeerStatus, parsePeerWork, peerToggleState, reconcilePending } from "../net-ui";
import { basename } from "../format";
import NodeDot from "../components/NodeDot";
import Toggle from "../components/Toggle";
import type { StoreState } from "../store";
import type { Job, NodeInfo, Peer } from "../types";

function hwLine(hw?: Partial<NodeInfo>): string {
  if (!hw) return "";
  return [hw.gpu, hw.cores && `${hw.cores} ${t("coresSuffix")}`, hw.ram_gb && `${hw.ram_gb} ${t("ramSuffix")}`]
    .filter(Boolean).join(" · ");
}

function PeerCard({ peer, jobs, renderOn, onToggle }: {
  peer: Peer; jobs: Job[]; renderOn: boolean; onToggle: (next: boolean) => void;
}) {
  const status = parsePeerStatus(peer);
  const compatible = status?.compatible !== false;
  const hw = hwLine(status?.hw);
  const blenders = (status?.blenders ?? []).join(", ");
  const dotClass = !compatible ? "bg-warn" : !peer.online ? "bg-border" : status?.work ? "bg-accent" : "bg-ok";
  const statusText = !compatible ? t("workerIncompatible") : !peer.online ? t("workerOffline")
    : status?.work ? t("workerRendering") : t("workerReady");
  const work = parsePeerWork(peer);
  const workJob = work ? jobs.find((j) => j.id === work.job_id) : null;

  return (
    <div className={`bg-panel border border-border rounded-[14px] px-5 py-4 ${!peer.online ? "opacity-50" : ""}`}>
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotClass}`} />
            <span className="font-medium truncate">{peer.name}</span>
          </div>
          {hw && <div className="text-sm text-dim mt-1">{hw}</div>}
          {!compatible && <div className="text-xs text-warn mt-1">{status?.compatibility_reason || t("workerIncompatibleHint")}</div>}
          {blenders && <div className="text-xs text-dim mt-0.5">{blenders}</div>}
          {work && (
            <div className="flex items-center gap-1.5 text-xs text-dim mt-1">
              <NodeDot nodeId={peer.node_id} name={peer.name} />
              <span>
                → {workJob ? basename(workJob.blend_path) : work.job_id.slice(0, 8)}
                {work.frame != null && ` · ${t("frameLabelShort")} ${work.frame}`}
              </span>
            </div>
          )}
        </div>
        <div className="flex items-center gap-3 shrink-0">
          <span className="text-xs text-dim">{statusText}</span>
          <div title={peer.online ? undefined : t("peerOfflineHint")}>
            <Toggle size="sm" tone="ok" checked={renderOn} disabled={!peer.online || !compatible}
                    label={t("peerRenderToggle")} onChange={onToggle} />
          </div>
        </div>
      </div>
    </div>
  );
}

export default function WorkersView({ state }: { state: StoreState }) {
  const n = state.node;
  const peers = [...state.peers].sort((a, b) => a.name.localeCompare(b.name));
  // оптимистичные значения тумблеров пиров: подтверждение приходит только со
  // следующим анонсом (до 2 с), поэтому флипаем сразу и снимаем, когда анонс
  // принёс то же самое
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  // номер последней команды на каждый узел: ответ устаревшего запроса не должен
  // затирать оптимистичное значение более свежего нажатия
  const seqRef = useRef<Record<string, number>>({});

  useEffect(() => {
    setPending((p) => reconcilePending(p, state.peers));
  }, [state.peers]);

  const togglePeer = (peer: Peer, next: boolean) => {
    const seq = (seqRef.current[peer.node_id] = (seqRef.current[peer.node_id] ?? 0) + 1);
    setPending((p) => ({ ...p, [peer.node_id]: next }));
    setError(null);
    api.setPeerRender(peer.node_id, next).catch((e: Error) => {
      if (seqRef.current[peer.node_id] !== seq) return;  // перекрыт более свежим нажатием
      setError(`${peer.name}: ${e.message}`);
      setPending((p) => {          // откат — команда не прошла
        const rest = { ...p };
        delete rest[peer.node_id];
        return rest;
      });
    });
  };

  return (
    <div className="px-9 py-7 max-w-[1240px]">
      <h1 className="text-[26px] font-bold tracking-tight mb-5">{t("workers")}</h1>
      {error && (
        <div className="mb-3 px-4 py-2 text-sm text-err bg-err/10 border border-err/40 rounded flex justify-between">
          <span>{error}</span>
          <button onClick={() => setError(null)} className="text-dim hover:text-white ml-4">✕</button>
        </div>
      )}
      <div className="flex flex-col gap-3">
        <div className="bg-panel border border-border rounded-[14px] px-5 py-4">
          <div className="flex items-center justify-between">
            <div>
              <div className="flex items-center gap-2">
                <span className={state.connected ? "text-ok" : "text-err"}>●</span>
                <span className="font-medium">{n?.name ?? "…"}</span>
                <span className="text-xs text-dim">({t("thisPcSuffix")})</span>
              </div>
              <div className="text-sm text-dim mt-1">
                {[n?.gpu, n?.cores && `${n.cores} ${t("coresSuffix")}`, n?.ram_gb && `${n.ram_gb} ${t("ramSuffix")}`]
                  .filter(Boolean).join(" · ")}
              </div>
            </div>
            <div className="flex items-center gap-4">
              <Toggle size="sm" tone="ok" checked={state.renderOn}
                      label={t("peerRenderToggle")}
                      onChange={(v) => {
                        setError(null);
                        api.setRender(v).catch((e: Error) => setError(e.message));
                      }} />
              <div className="w-40">
                <div className="text-right text-sm text-accent mb-1">
                  {Math.round(Math.min(100, n?.cpu_percent ?? 0))}%
                </div>
                <div className="h-1 rounded bg-panel2 overflow-hidden">
                  <div className="h-full bg-accent transition-all"
                       style={{ width: `${Math.min(100, n?.cpu_percent ?? 0)}%` }} />
                </div>
              </div>
            </div>
          </div>
        </div>
        {peers.map((p) => (
          <PeerCard key={p.node_id} peer={p} jobs={state.jobs}
                    renderOn={peerToggleState(p, pending)}
                    onToggle={(next) => togglePeer(p, next)} />
        ))}
      </div>
    </div>
  );
}
