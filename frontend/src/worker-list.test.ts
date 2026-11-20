import { describe, expect, it } from "vitest";
import { farmWorkers } from "./worker-list";
import { workersOnJob } from "./net-ui";
import { emptyState } from "./store";
import type { Job, Peer } from "./types";
const peer = (id: string, frame: number | null = null, extra = {}): Peer => ({ node_id: id, name: id,
  online: true, address: "1.2.3.4", api_port: 8720, last_seen: 0,
  status_json: JSON.stringify({ work: { job_id: "job", frame }, ...extra }) });
describe("worker lists", () => {
  it("онлайн-счётчик и список не дублируют self и потерявшие связь узлы", () => {
    const workers = farmWorkers({ ...emptyState, settings: { node_id: "self" }, peers: [peer("self"), peer("b", 0), peer("b", 0), { ...peer("c"), online: false }] });
    expect(workers.map((w) => w.node_id)).toEqual(["self", "b"]);
    expect(workers[1]).toMatchObject({ phase: "rendering", frame: 0 });
  });
  it("подготовка сцены видна, но не считается расчётом кадров", () => {
    const workers = farmWorkers({ ...emptyState, jobs: [{ local_phase: "preparing", current_frame: null } as Job], peers: [peer("b"), peer("c", 4)] });
    expect(workers.map((w) => w.phase)).toEqual(["preparing", "preparing", "rendering"]);
    expect(workers.filter((w) => w.phase === "rendering")).toHaveLength(1);
  });
  it("несовместимый узел не входит в список текущего рендера даже со старым work", () => {
    const peers = [peer("b", 4, { compatible: false }), peer("c", 6), peer("c", 6)];
    expect(farmWorkers({ ...emptyState, peers }).filter((w) => w.phase === "rendering").map((w) => w.node_id)).toEqual(["c"]);
    expect(workersOnJob("job", peers, null, null)).toMatchObject([{ node_id: "c", frame: 6 }]);
  });
});
