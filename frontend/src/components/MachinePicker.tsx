import { t } from "../strings";
import type { MachineRow } from "../machine-picker";

/**
 * Спека 2026-09-21: чекбокс-список машин фермы (эта + пиры) — общий для
 * «Собрать логи» и «Развернуть версию» в Настройках. Оффлайн-пир — disabled.
 */
export default function MachinePicker({ rows, selected, onChange, disabled }: {
  rows: MachineRow[];
  selected: string[];
  onChange: (next: string[]) => void;
  disabled?: boolean;
}) {
  const toggle = (id: string, on: boolean) =>
    onChange(on ? [...selected, id] : selected.filter((x) => x !== id));
  const selectable = rows.filter((r) => r.online).map((r) => r.node_id);
  const allOn = selectable.length > 0 && selectable.every((id) => selected.includes(id));
  return (
    <div className="flex flex-col gap-1.5">
      <label className="flex items-center gap-2 text-xs text-dim cursor-pointer select-none">
        <input type="checkbox" checked={allOn} disabled={disabled || selectable.length === 0}
               onChange={(e) => onChange(e.target.checked ? selectable : [])} />
        {t("machinesAll")}
      </label>
      {rows.length === 0 && <div className="text-xs text-dim">{t("machinesNone")}</div>}
      {rows.map((r) => (
        <label key={r.node_id}
               className={`flex items-center gap-2 text-sm select-none ${r.online ? "cursor-pointer" : "opacity-50 cursor-not-allowed"}`}
               title={r.online ? undefined : t("peerOfflineHint")}>
          <input type="checkbox" checked={selected.includes(r.node_id)}
                 disabled={disabled || !r.online}
                 onChange={(e) => toggle(r.node_id, e.target.checked)} />
          <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${r.online ? "bg-ok" : "bg-border"}`} />
          <span className="truncate">{r.name}</span>
          {r.isSelf && <span className="text-xs text-dim">· {t("thisPcSuffix")}</span>}
          <span className="ml-auto text-xs text-dim font-mono shrink-0">
            {r.version ? `v${r.version}` : "—"}
          </span>
        </label>
      ))}
    </div>
  );
}
