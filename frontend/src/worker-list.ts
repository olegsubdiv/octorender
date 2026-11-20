import { parsePeerStatus, parsePeerWork } from "./net-ui";
import type { AppState, WorkerRef } from "./types";

/** Счётчик и его раскрывающийся список используют один снимок, включая этот ПК. */
export function farmWorkers(state: AppState): WorkerRef[] {
  const selfId = typeof state.settings.node_id === "string" ? state.settings.node_id : "self";
  const active = state.jobs.find((j) => j.current_frame != null)
    ?? state.jobs.find((j) => j.local_phase != null);
  const out: WorkerRef[] = [{
    node_id: selfId, name: state.node?.name ?? "…", online: true, isSelf: true,
    frame: active?.current_frame,
    phase: active?.current_frame != null ? "rendering" : active ? "preparing" : "ready",
  }];
  for (const peer of state.peers) {
    if (!peer.online || out.some((w) => w.node_id === peer.node_id)) continue;
    const work = parsePeerWork(peer);
    out.push({ node_id: peer.node_id, name: peer.name, online: true, isSelf: false,
      frame: work?.frame,
      phase: parsePeerStatus(peer)?.compatible === false ? "incompatible"
        : work ? work.frame == null ? "preparing" : "rendering" : "ready" });
  }
  return out;
}
