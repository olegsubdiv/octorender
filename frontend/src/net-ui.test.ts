import { describe, expect, it } from "vitest";
import {
  currentRender, deliveryBadgeState, needsApproval, nodeColor, offlineContributor, orderedJobs,
  parsePeerWork, peerRenderOn, peerToggleState, pluralRu, reconcilePending, workersOnJob,
} from "./net-ui";
import type { Job, Peer } from "./types";

const peer = (over: Partial<Peer>): Peer => ({
  node_id: "n", name: "N", address: "1.2.3.4", api_port: 8720,
  last_seen: 0, online: true, status_json: null, ...over,
});
const working = (id: string, jobId: string, online = true, frame: number | null = 5) =>
  peer({ node_id: id, name: id.toUpperCase(), online,
         status_json: JSON.stringify({ status: "rendering", work: { job_id: jobId, frame } }) });

describe("nodeColor", () => {
  it("детерминирован", () => expect(nodeColor("abc")).toBe(nodeColor("abc")));
  it("возвращает hex из палитры", () => expect(nodeColor("abc")).toMatch(/^#[0-9a-f]{6}$/i));
  it("разные id дают разброс", () => {
    const set = new Set(["a", "bb", "ccc", "dddd", "eeeee"].map(nodeColor));
    expect(set.size).toBeGreaterThan(1);
  });
});

describe("parsePeerWork", () => {
  it("достаёт work", () =>
    expect(parsePeerWork(working("b", "job1"))).toEqual({ job_id: "job1", frame: 5 }));
  it("null без работы", () =>
    expect(parsePeerWork(peer({ status_json: JSON.stringify({ status: "ready" }) }))).toBeNull());
  it("битый json не роняет", () =>
    expect(parsePeerWork(peer({ status_json: "{oops" }))).toBeNull());
});

describe("currentRender", () => {
  const task = (id: string, fields: Partial<Job> = {}) =>
    ({ id, status: "RENDERING", current_frame: null, local_phase: null, ...fields }) as Job;

  it("оставляет анализ, упаковку, подготовку и ожидание доставки в очереди", () => {
    const jobs = [
      task("pack", { status: "ANALYZING", local_phase: "упаковка ресурсов…" }),
      task("prepare", { status: "QUEUED", local_phase: "Подготовка задачи…" }),
      task("waiting", { frames_awaiting_delivery: 2 }),
    ];
    const incompatible = peer({ status_json: JSON.stringify({
      compatible: false, work: { job_id: "waiting", frame: 6 },
    }) });
    expect(currentRender(jobs, [
      working("preparing", "waiting", true, null),
      working("offline", "waiting", false),
      working("self", "waiting"),
      incompatible,
    ], "self")).toBeUndefined();
  });

  it("ставит фактический локальный кадр выше упаковки и сетевого рендера", () => {
    const local = task("local", { current_frame: 0 });
    const jobs = [task("pack", { status: "ANALYZING", local_phase: "pack" }), task("remote"), local];
    expect(currentRender(jobs, [working("worker", "remote")], null)).toEqual({ job: local, frame: 0 });
  });

  it("показывает кадр онлайн-воркера, даже если этот ПК ещё готовит ту же задачу", () => {
    const remote = task("remote", { local_phase: "Подготовка задачи…" });
    expect(currentRender([task("waiting"), remote], [working("worker", "remote", true, 9)], "self"))
      .toEqual({ job: remote, frame: 9 });
  });
});

describe("workersOnJob", () => {
  const peers = [working("b", "job1"), working("c", "job2"), working("d", "job1", false)];
  it("включает только онлайн-пиров этой задачи", () => {
    const w = workersOnJob("job1", peers, null, null).map((x) => x.node_id).sort();
    expect(w).toEqual(["b"]);
  });
  it("добавляет свой узел при совпадении активного рендера", () => {
    const w = workersOnJob("job1", peers, { node_id: "a", name: "A" }, "job1");
    expect(w.find((x) => x.isSelf)).toMatchObject({ node_id: "a", isSelf: true });
  });
  it("не добавляет свой узел, если он рендерит другое", () => {
    expect(workersOnJob("job1", peers, { node_id: "a", name: "A" }, "job2")
      .some((x) => x.isSelf)).toBe(false);
  });
});

describe("deliveryBadgeState", () => {
  it("none при нуле", () => expect(deliveryBadgeState(0, true)).toBe("none"));
  it("normal при живом владельце", () => expect(deliveryBadgeState(3, true)).toBe("normal"));
  it("warn при недоступном владельце", () => expect(deliveryBadgeState(3, false)).toBe("warn"));
});

describe("offlineContributor", () => {
  it("находит офлайн-воркера этой задачи", () => {
    const peers = [working("b", "job1", true), working("d", "job1", false)];
    expect(offlineContributor("job1", peers)?.node_id).toBe("d");
  });
  it("null если все живы", () =>
    expect(offlineContributor("job1", [working("b", "job1", true)])).toBeNull());
});

describe("peerRenderOn", () => {
  it("читает render_on из status_json пира", () =>
    expect(peerRenderOn({ status_json: JSON.stringify({ render_on: true }) } as any)).toBe(true));
  it("false при отсутствии status_json", () =>
    expect(peerRenderOn({ status_json: null } as any)).toBe(false));
  it("false при битом json", () =>
    expect(peerRenderOn({ status_json: "{oops" } as any)).toBe(false));
  it("false при render_on: false", () =>
    expect(peerRenderOn({ status_json: JSON.stringify({ render_on: false }) } as any)).toBe(false));
});

describe("peerToggleState", () => {
  it("предпочитает pending значению из анонса", () => {
    const p = peer({ node_id: "n", status_json: JSON.stringify({ render_on: false }) });
    expect(peerToggleState(p, { n: true })).toBe(true);
  });
  it("падает на значение из анонса, если pending нет", () => {
    const p = peer({ node_id: "n", status_json: JSON.stringify({ render_on: true }) });
    expect(peerToggleState(p, {})).toBe(true);
  });
});

describe("reconcilePending", () => {
  it("снимает запись, подтверждённую анонсом", () => {
    const peers = [peer({ node_id: "n", status_json: JSON.stringify({ render_on: true }) })];
    expect(reconcilePending({ n: true }, peers)).toEqual({});
  });
  it("оставляет неподтверждённую запись", () => {
    const peers = [peer({ node_id: "n", status_json: JSON.stringify({ render_on: false }) })];
    expect(reconcilePending({ n: true }, peers)).toEqual({ n: true });
  });
  it("отбрасывает узел, пропавший из списка пиров", () => {
    expect(reconcilePending({ n: true }, [])).toEqual({});
  });
  it("возвращает тот же объект, если ничего не изменилось", () => {
    const peers = [peer({ node_id: "n", status_json: JSON.stringify({ render_on: false }) })];
    const pending = { n: true };
    expect(reconcilePending(pending, peers)).toBe(pending);
  });
});

describe("orderedJobs", () => {
  const job = (id: string, owner_id: string | null): Job => ({ id, owner_id } as any);
  it("свои (включая owner_id: null) — перед чужими, порядок групп сохраняется", () => {
    const jobs = [job("a", "self"), job("b", "other"), job("c", null), job("d", "self")];
    expect(orderedJobs(jobs, "self").map((j) => j.id)).toEqual(["a", "c", "d", "b"]);
  });
  it("несколько чужих узлов остаются одним блоком в исходном порядке", () => {
    const jobs = [job("a", "peer1"), job("b", "self"), job("c", "peer2")];
    expect(orderedJobs(jobs, "self").map((j) => j.id)).toEqual(["b", "a", "c"]);
  });
});

describe("needsApproval", () => {
  it("true когда approved: false", () => expect(needsApproval({ approved: false })).toBe(true));
  it("true когда approved отсутствует", () => expect(needsApproval({})).toBe(true));
  it("false когда approved: true", () => expect(needsApproval({ approved: true })).toBe(false));
});

describe("pluralRu", () => {
  const f: [string, string, string] = ["машина", "машины", "машин"];
  it.each([[1, "машина"], [2, "машины"], [5, "машин"], [11, "машин"], [21, "машина"], [24, "машины"]])(
    "%i → %s", (n, w) => expect(pluralRu(n, f)).toBe(w));
});
