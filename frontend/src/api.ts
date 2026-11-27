import type { CollectionPick, Job, JobPaths, VariantSelection, UpdateStatus } from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, {
    headers: { "Content-Type": "application/json" }, ...init,
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({ detail: r.statusText }));
    throw new Error(typeof body.detail === "string" ? body.detail : r.statusText);
  }
  return (r.status === 204 ? undefined : r.json()) as Promise<T>;
}

export interface JobPatch {
  sort_order?: number; scene?: string; frame_start?: number; frame_end?: number;
  blender_id?: string | null; output_override?: string | null;
  extra_args?: string | null;
  // спека 2026-09-21: «всё равно рендерить по сети» при путевых варнингах
  force_network?: boolean;
}

export interface NodeResult {
  node_id: string; name: string | null; ok: boolean; error: string | null;
  restarting?: boolean;
}

export interface RenderDevice {
  value: string;
  name: string;
  backend: string;
}

export const api = {
  checkUpdates: () => req<UpdateStatus>("/api/updates/check", { method: "POST" }),
  installUpdate: () => req<UpdateStatus>("/api/updates/install", { method: "POST" }),
  addJobs: (paths: string[]) =>
    req("/api/jobs", { method: "POST", body: JSON.stringify({ blend_paths: paths }) }),
  getJob: (id: string) => req<Record<string, unknown>>(`/api/jobs/${id}`),
  // только хвост: модалка опрашивает лог каждые 2 с, а показывает последние
  // 200 строк — качать многомегабайтный файл целиком незачем
  getLog: (id: string, tailBytes = 64 * 1024) =>
    fetch(`/api/jobs/${id}/log?tail_bytes=${tailBytes}`).then((r) => {
      if (!r.ok) throw new Error(r.statusText);
      return r.text();
    }),
  jobPaths: (id: string) => req<JobPaths>(`/api/jobs/${id}/paths`),
  jobAction: (id: string, action: "pause" | "resume" | "cancel") =>
    req(`/api/jobs/${id}/action`, { method: "POST", body: JSON.stringify({ action }) }),
  patchJob: (id: string, body: JobPatch) =>
    req(`/api/jobs/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteJob: (id: string) => req(`/api/jobs/${id}`, { method: "DELETE" }),
  hideJob: (id: string) => req(`/api/jobs/${id}/hide`, { method: "POST" }),
  createVariants: (
    id: string,
    body: { selections: VariantSelection[]; collections: CollectionPick[] | null },
  ) => req<{ created: Job[]; skipped: number }>(`/api/jobs/${id}/variants`, {
    method: "POST", body: JSON.stringify(body),
  }),
  setJobEnabled: (id: string, enabled: boolean) =>
    req(`/api/jobs/${id}/enabled`, { method: "POST", body: JSON.stringify({ enabled }) }),
  setRender: (on: boolean) =>
    req("/api/render", { method: "POST", body: JSON.stringify({ on }) }),
  setPeerRender: (nodeId: string, on: boolean) =>
    req(`/api/peers/${nodeId}/render`, { method: "POST", body: JSON.stringify({ on }) }),
  retryJob: (id: string) =>
    req(`/api/jobs/${id}/action`, { method: "POST", body: JSON.stringify({ action: "retry" }) }),
  putSettings: (partial: Record<string, unknown>) =>
    req("/api/settings", { method: "PUT", body: JSON.stringify(partial) }),
  scanBlenders: () => req("/api/blenders/scan", { method: "POST" }),
  getRenderDevices: () => req<RenderDevice[]>("/api/blenders/render-devices"),
  // спека 2026-09-21: диагностика и деплой по выбранным машинам
  collectLogs: (nodeIds: string[]) =>
    req<{ path: string; dir: string; results: NodeResult[] }>("/api/logs/collect", {
      method: "POST", body: JSON.stringify({ node_ids: nodeIds }),
    }),
  deploy: (nodeIds: string[]) =>
    req<{ version: string; results: NodeResult[] }>("/api/deploy", {
      method: "POST", body: JSON.stringify({ node_ids: nodeIds }),
    }),
  previewUrl: (id: string, bust: number) => `/api/jobs/${id}/preview?v=${bust}`,
  // миниатюра конкретного кадра для скраб-превью очереди; 404 если кадр не готов
  frameThumbUrl: (id: string, frame: number) => `/api/jobs/${id}/frame/${frame}/thumb`,
};
