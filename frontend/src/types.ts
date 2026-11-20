export type JobStatus =
  | "ANALYZING" | "QUEUED" | "RENDERING" | "DONE" | "ERROR" | "CANCELED";

export interface SceneInfo {
  name: string; frame_start: number; frame_end: number;
  camera: string | null; engine: string; output_path: string; file_format: string;
  // probe v2: отсутствуют у легаси-анализов, сделанных до этой версии зонда
  view_layers?: { name: string; use: boolean }[];
  cameras?: string[];
  collections?: { name: string; render: boolean }[];
}

export interface Job {
  id: string; blend_path: string; scene: string;
  frame_start: number; frame_end: number;
  blender_id: string | null; output_override: string | null;
  sort_order: number; status: JobStatus; error: string | null;
  created_at: number; frames_total: number; frames_done: number;
  frames_failed: number; current_frame: number | null;
  engine: string | null; file_format: string | null;
  scenes: SceneInfo[]; avg_frame_seconds: number | null;
  render_started_at: number | null; last_output_file: string | null;
  output_path: string | null;
  owner_id: string | null;
  local_phase: string | null;
  frames_awaiting_delivery: number;
  warnings: string[];
  enabled: boolean;
  extra_args: string | null;
  approved: boolean;
  view_layer: string | null;
  camera: string | null;
  collections_json: string | null;
  bundle_id: string | null;
  output_resolved: string | null;
  // спека 2026-09-21: «всё равно рендерить по сети» при путевых варнингах
  force_network: boolean;
}

export interface VariantSelection {
  scene: string;
  view_layer: string;
  camera: string;
}

export interface CollectionPick {
  name: string;
  render: boolean;
}

export interface RenderProgress {
  frame: number; sample: number; total: number;
  remaining_s: number | null; mem: string | null;
}

export interface FrameInfo {
  frame: number; status: string; output_file: string | null;
  node_id?: string | null;
  started_at?: number | null;
  finished_at?: number | null;
  delivered?: number | boolean | null;
  generation?: number;
}

export interface NodeInfo {
  name: string; gpu?: string | null; cores?: number;
  ram_gb?: number; cpu_percent?: number; app_version?: string;
}

export interface BlenderInfo { id: string; version: string; path: string }

export interface Peer {
  node_id: string; name: string; address: string; api_port: number;
  last_seen: number; online: boolean; status_json?: string | null;
}

export interface NetContext {
  peers: Peer[];
  self: { node_id: string; name: string } | null;
  selfActiveJobId: string | null;
}

export interface AppState {
  renderOn: boolean;
  jobs: Job[];
  node: NodeInfo | null;
  blenders: BlenderInfo[];
  settings: Record<string, unknown>;
  connected: boolean;
  peers: Peer[];
  updates?: UpdateStatus | null;
}

export interface UpdateStatus {
  status: "idle" | "checking" | "available" | "up_to_date" | "downloading" | "restarting" | "error";
  current_version: string;
  checked_at: number | null;
  error: string | null;
  install_supported: boolean;
  release: { version: string; release_url: string; published_at: string | null; notes: string } | null;
}

export interface WorkerRef {
  node_id: string;
  name: string;
  online: boolean;
  isSelf: boolean;
  frame?: number | null;
  phase?: "rendering" | "preparing" | "ready" | "incompatible";
}

export interface JobPaths {
  // I2: null, если файла реально нет на диске — фронт дизейблит кнопку по
  // этому признаку, а не только по «paths ещё не загружен»
  blend_path: string | null;
  output_dir: string | null;
  last_frame: string | null;
  log_path: string | null;
}
