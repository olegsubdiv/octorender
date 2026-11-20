/**
 * Спека 2026-09-21: список машин для сбора логов / деплоя — эта машина
 * первой, затем пиры по имени; версия узла — из анонса (hw.app_version).
 * Оффлайн-пир выбрать нельзя (disabled), он показывается ради честности.
 */
import { parsePeerStatus } from "./net-ui";
import type { NodeInfo, Peer } from "./types";

export interface MachineRow {
  node_id: string;
  name: string;
  version: string | null;
  online: boolean;
  isSelf: boolean;
}

export function machineRows(
  selfId: string | null, node: NodeInfo | null, peers: Peer[],
): MachineRow[] {
  const rows: MachineRow[] = [];
  if (selfId) {
    rows.push({ node_id: selfId, name: node?.name ?? selfId.slice(0, 8),
      version: node?.app_version ?? null, online: true, isSelf: true });
  }
  const others = peers
    .filter((p) => p.node_id !== selfId)
    .map((p) => {
      const hw = parsePeerStatus(p)?.hw;
      const v = hw && typeof hw["app_version"] === "string" ? (hw["app_version"] as string) : null;
      return { node_id: p.node_id, name: p.name || p.node_id.slice(0, 8),
        version: v, online: p.online, isSelf: false };
    })
    .sort((a, b) => Number(b.online) - Number(a.online) || a.name.localeCompare(b.name));
  return [...rows, ...others];
}

/** Снять из выбора то, что выбрать больше нельзя (пир ушёл в оффлайн). */
export function pruneSelection(selected: string[], rows: MachineRow[]): string[] {
  const ok = new Set(rows.filter((r) => r.online).map((r) => r.node_id));
  return selected.filter((id) => ok.has(id));
}
