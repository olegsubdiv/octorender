import { describe, expect, it } from "vitest";
import { machineRows, pruneSelection } from "./machine-picker";
import type { Peer } from "./types";

const peer = (over: Partial<Peer>): Peer => ({
  node_id: "n", name: "N", address: "1.2.3.4", api_port: 8720,
  last_seen: 0, online: true, status_json: null, ...over,
});

describe("machineRows", () => {
  it("эта машина первой, версия из node, затем онлайн-пиры по имени, оффлайн в конце", () => {
    const rows = machineRows("me", { name: "WORK", app_version: "0.9.1" }, [
      peer({ node_id: "z", name: "Zeta", status_json: JSON.stringify({ hw: { app_version: "0.9.0" } }) }),
      peer({ node_id: "a", name: "Alpha", online: false }),
      peer({ node_id: "b", name: "Beta" }),
      peer({ node_id: "me", name: "WORK" }), // свой анонс не дублируется
    ]);
    expect(rows.map((r) => r.node_id)).toEqual(["me", "b", "z", "a"]);
    expect(rows[0]).toMatchObject({ isSelf: true, online: true, version: "0.9.1", name: "WORK" });
    expect(rows[2].version).toBe("0.9.0");
    expect(rows[1].version).toBeNull();
    expect(rows[3].online).toBe(false);
  });
  it("без своего id — только пиры", () => {
    expect(machineRows(null, null, [peer({ node_id: "b", name: "B" })]).map((r) => r.node_id))
      .toEqual(["b"]);
  });
});

describe("pruneSelection", () => {
  it("снимает оффлайн и неизвестные", () => {
    const rows = machineRows("me", null, [peer({ node_id: "a", online: false }), peer({ node_id: "b" })]);
    expect(pruneSelection(["me", "a", "b", "ghost"], rows)).toEqual(["me", "b"]);
  });
});
