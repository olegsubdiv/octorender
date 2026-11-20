import { useEffect, useState } from "react";
import type { AppState, Job, NodeInfo, Peer, RenderProgress } from "./types";

export const emptyState: AppState = {
  renderOn: false, jobs: [], node: null,
  blenders: [], settings: {}, connected: false, peers: [],
  updates: null,
};

export type WsEvent =
  | ({ type: "state"; render_on: boolean; jobs: Job[]; node: NodeInfo;
       blenders: AppState["blenders"]; settings: AppState["settings"]; peers: Peer[]; updates?: AppState["updates"] })
  | { type: "updates"; updates: AppState["updates"] }
  | { type: "job_update"; job: Job }
  | { type: "job_deleted"; job_id: string }
  | { type: "job_hidden"; job_id: string }
  | { type: "queue_update"; running: boolean }
  | { type: "node"; node: NodeInfo }
  | { type: "peers"; peers: Peer[] }
  | { type: "progress"; job_id: string; frame: number; sample: number;
      total: number; remaining_s?: number | null; mem?: string | null };

export function applyEvent(state: AppState, evt: WsEvent): AppState {
  switch (evt.type) {
    case "state":
      return { ...state, renderOn: evt.render_on, jobs: evt.jobs,
               node: evt.node, blenders: evt.blenders, settings: evt.settings,
               peers: evt.peers, updates: evt.updates ?? null };
    case "updates":
      return { ...state, updates: evt.updates };
    case "peers":
      return { ...state, peers: evt.peers };
    case "job_update": {
      const exists = state.jobs.some((j) => j.id === evt.job.id);
      const jobs = exists
        ? state.jobs.map((j) => (j.id === evt.job.id ? evt.job : j))
        : [...state.jobs, evt.job];
      return { ...state, jobs };
    }
    case "job_deleted":
    case "job_hidden":   // локальное скрытие чужой DONE — для UI это исчезновение
      return { ...state, jobs: state.jobs.filter((j) => j.id !== evt.job_id) };
    case "queue_update":
      return { ...state, renderOn: evt.running };
    case "node":
      return { ...state, node: evt.node };
    default:
      return state;
  }
}

export function useAppState(): AppState & { lastProgress: Record<string, RenderProgress> } {
  const [state, setState] = useState<AppState>(emptyState);
  const [lastProgress, setLastProgress] = useState<Record<string, RenderProgress>>({});

  useEffect(() => {
    let ws: WebSocket | null = null;
    let closed = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const connect = () => {
      if (closed) return;
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => setState((s) => ({ ...s, connected: true }));
      ws.onmessage = (m) => {
        const evt = JSON.parse(m.data) as WsEvent;
        if (evt.type === "progress") {
          setLastProgress((p) => ({ ...p, [evt.job_id]: {
            frame: evt.frame, sample: evt.sample, total: evt.total,
            remaining_s: evt.remaining_s ?? null, mem: evt.mem ?? null,
          } }));
        } else {
          setState((s) => applyEvent(s, evt));
        }
      };
      ws.onclose = () => {
        setState((s) => ({ ...s, connected: false }));
        if (!closed) timer = setTimeout(connect, 2000);
      };
    };
    connect();
    return () => {
      closed = true;
      if (timer) clearTimeout(timer);
      ws?.close();
    };
  }, []);

  return { ...state, lastProgress };
}

export type StoreState = ReturnType<typeof useAppState>;
