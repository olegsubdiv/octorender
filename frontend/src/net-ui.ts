import type { Job, Peer, WorkerRef } from "./types";

// Спокойная палитра узлов (тёмная тема, различимые, не «радуга»)
const NODE_PALETTE = [
  "#5ac8e0", "#7c9cf0", "#9d7cf0", "#e07cc0",
  "#e0a24e", "#6ccf7a", "#d0705a",
];

export function nodeColor(nodeId: string): string {
  let h = 0;
  for (const ch of nodeId) h = (h + ch.charCodeAt(0)) % NODE_PALETTE.length;
  return NODE_PALETTE[h];
}

interface PeerStatus {
  protocol_version?: number;
  compatible?: boolean;
  authenticated?: boolean;
  compatibility_reason?: string;
  status?: string;
  work?: { job_id: string; frame: number | null } | null;
  blenders?: string[];
  hw?: Record<string, unknown>;
}

export function parsePeerStatus(peer: Peer): PeerStatus | null {
  if (!peer.status_json) return null;
  try {
    return JSON.parse(peer.status_json) as PeerStatus;
  } catch {
    return null;
  }
}

export function parsePeerWork(peer: Peer): { job_id: string; frame: number | null } | null {
  const w = parsePeerStatus(peer)?.work;
  return w && w.job_id ? { job_id: w.job_id, frame: w.frame ?? null } : null;
}

/** Статус RENDERING может означать ожидание доставки или воркера. */
export function currentRender(jobs: Job[], peers: Peer[], selfId: string | null):
  { job: Job; frame: number } | undefined {
  const rendering = jobs.filter((job) => job.status === "RENDERING");
  const local = rendering.find((job) => job.current_frame != null);
  if (local?.current_frame != null) return { job: local, frame: local.current_frame };

  const peerFrames = new Map<string, number>();
  for (const peer of peers) {
    if (!peer.online || peer.node_id === selfId) continue;
    const status = parsePeerStatus(peer);
    const work = status?.work;
    if (status?.compatible !== false && work?.frame != null && !peerFrames.has(work.job_id)) {
      peerFrames.set(work.job_id, work.frame);
    }
  }
  for (const job of rendering) {
    const frame = peerFrames.get(job.id);
    if (frame != null) return { job, frame };
  }
}

export function workersOnJob(
  jobId: string, peers: Peer[],
  self: { node_id: string; name: string } | null,
  selfActiveJobId: string | null,
  selfFrame?: number | null,
): WorkerRef[] {
  const out: WorkerRef[] = [];
  for (const p of peers) {
    if (self && p.node_id === self.node_id) continue; // себя добавим отдельно
    const work = parsePeerWork(p);
    if (p.online && parsePeerStatus(p)?.compatible !== false && work?.job_id === jobId
        && !out.some((w) => w.node_id === p.node_id)) {
      out.push({ node_id: p.node_id, name: p.name, online: true, isSelf: false,
                 frame: work.frame, phase: work.frame == null ? "preparing" : "rendering" });
    }
  }
  if (self && selfActiveJobId === jobId) {
    out.push({ node_id: self.node_id, name: self.name, online: true, isSelf: true,
               frame: selfFrame, phase: selfFrame === null ? "preparing" : "rendering" });
  }
  return out;
}

export function deliveryBadgeState(
  framesAwaiting: number, ownerOnline: boolean,
): "none" | "normal" | "warn" {
  if (framesAwaiting <= 0) return "none";
  return ownerOnline ? "normal" : "warn";
}

export function offlineContributor(jobId: string, peers: Peer[]): Peer | null {
  return peers.find((p) => !p.online && parsePeerWork(p)?.job_id === jobId) ?? null;
}

export function peerRenderOn(peer: { status_json?: string | null }): boolean {
  try {
    return !!JSON.parse(peer.status_json || "{}").render_on;
  } catch {
    return false;
  }
}

/** Значение тумблера воркера: оптимистичное, пока его не подтвердил анонс. */
export function peerToggleState(
  peer: { node_id: string; status_json?: string | null },
  pending: Record<string, boolean>,
): boolean {
  return pending[peer.node_id] ?? peerRenderOn(peer);
}

/**
 * Снимает оптимистичные значения, которые уже подтвердил анонс, и записи
 * узлов, пропавших из списка (иначе ключ жил бы до перезапуска и «воскресил»
 * бы устаревшее значение, вернись узел под тем же id).
 * Возвращает ИСХОДНЫЙ объект, если ничего не изменилось — иначе setState
 * дёргал бы ре-рендер на каждом анонсе.
 */
export function reconcilePending(
  pending: Record<string, boolean>,
  peers: { node_id: string; status_json?: string | null }[],
): Record<string, boolean> {
  const next: Record<string, boolean> = {};
  for (const peer of peers) {
    const want = pending[peer.node_id];
    if (want != null && peerRenderOn(peer) !== want) next[peer.node_id] = want;
  }
  const keys = Object.keys(next);
  const unchanged = keys.length === Object.keys(pending).length
    && keys.every((k) => pending[k] === next[k]);
  return unchanged ? pending : next;
}

export function needsApproval(job: { approved?: boolean }): boolean {
  return !job.approved;
}

/**
 * Свои задачи (owner_id === selfId либо ещё не проставлен) — сверху, в
 * исходном порядке; чужие (пришедшие от других узлов реплики) — единым
 * блоком в конце, тоже сохраняя исходный порядок. sort_order чужих задач
 * не реплицируется (см. backend db.py), поэтому их место в очереди не
 * гарантировано без этой группировки на фронте.
 */
export function orderedJobs(jobs: Job[], selfId: string | null): Job[] {
  const own = jobs.filter((j) => j.owner_id === selfId || j.owner_id == null);
  const foreign = jobs.filter((j) => !(j.owner_id === selfId || j.owner_id == null));
  return [...own, ...foreign];
}

export function pluralRu(n: number, [one, few, many]: [string, string, string]): string {
  const m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20)) return few;
  return many;
}
