import { useState } from "react";
import { api } from "../api";
import { t, getLang } from "../strings";
import type { StoreState } from "../store";

export default function UpdateSettings({ state, onPreferenceChange, onError }: {
  state: StoreState; onPreferenceChange: (partial: Record<string, unknown>) => void;
  onError: (error: Error) => void;
}) {
  const [busy, setBusy] = useState(false);
  const update = state.updates;
  const checking = update?.status === "checking";
  const installing = update?.status === "downloading" || update?.status === "restarting";
  const active = state.jobs.some((job) => job.status === "RENDERING"
    || (job.status === "ANALYZING" && (job.owner_id == null || job.owner_id === state.settings["node_id"])));
  const action = async (install: boolean) => {
    setBusy(true);
    try {
      if (install) await api.installUpdate();
      else await api.checkUpdates();
    } catch (error) {
      onError(error instanceof Error ? error : new Error(String(error)));
    } finally {
      setBusy(false);
    }
  };
  const btn = "text-xs px-3 py-2 bg-panel2 border border-border rounded-lg shrink-0 disabled:opacity-40 disabled:cursor-not-allowed";
  return <div className="flex flex-col gap-3 border-b border-border pb-4">
    <div className="flex items-center justify-between gap-3">
      <span className="text-sm">{t("githubUpdates")}</span>
      <button className={btn} disabled={busy || checking || installing} onClick={() => action(false)}>
        {checking ? t("checkingUpdates") : t("checkUpdates")}
      </button>
    </div>
    <label className="flex items-center justify-between gap-3 text-xs text-mid">
      {t("autoCheckUpdates")}
      <input type="checkbox" checked={state.settings["auto_check_updates"] !== false}
        disabled={busy || installing} onChange={(e) => onPreferenceChange({auto_check_updates: e.target.checked})} />
    </label>
    <label className="flex items-center justify-between gap-3 text-xs text-mid">
      {t("updatePrereleases")}
      <input type="checkbox" checked={state.settings["update_prereleases"] === true}
        disabled={busy || installing} onChange={(e) => onPreferenceChange({update_prereleases: e.target.checked})} />
    </label>
    <div className="text-xs text-dim">{t("updateCheckSchedule")}</div>
    {update?.checked_at != null && <div className="text-[11px] text-dim">
      {t("updateCheckedAt")}: {new Date(update.checked_at * 1000).toLocaleString(getLang() === "ru" ? "ru-RU" : "en-US")}
    </div>}
    {update?.status === "up_to_date" && <div className="text-xs text-ok">{t("updateCurrent")}</div>}
    {update?.error && <div role="alert" className="text-xs text-err">{update.error}</div>}
    {update?.release && <div className="rounded-lg border border-accent/20 bg-accent/5 p-3 flex flex-col gap-2">
      <div className="text-sm text-soft font-semibold">{t("updateAvailable")} · v{update.release.version}</div>
      <a className="text-xs text-accent hover:underline" href={update.release.release_url} target="_blank" rel="noreferrer">
        {t("updateReleasePage")}
      </a>
      {update.release.notes && <div className="text-xs text-mid whitespace-pre-wrap break-words max-h-40 overflow-y-auto">
        {update.release.notes}
      </div>}
      <button className={btn + " text-soft self-start"} disabled={busy || checking || installing || active || !update.install_supported}
        onClick={() => action(true)}>
        {update.status === "restarting" ? t("restarting") : installing ? t("downloadingUpdate") : t("installUpdate")}
      </button>
      <div className="text-xs text-dim">{active ? t("updateWaitForIdle")
        : !update.install_supported ? t("updateExeRequired") : t("updateRestartNote")}</div>
    </div>}
  </div>;
}
