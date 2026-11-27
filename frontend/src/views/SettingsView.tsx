import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { t } from "../strings";
import Toggle from "../components/Toggle";
import type { StoreState } from "../store";
import type { NodeResult, RenderDevice } from "../api";
import MachinePicker from "../components/MachinePicker";
import { machineRows, pruneSelection } from "../machine-picker";
import { native } from "../native";
import { findBlockedFlag } from "../cli-args-check";
import UpdateSettings from "../components/UpdateSettings";

interface Preset { name: string; args: string }

// settings.json правится руками и через PUT /api/settings без схемы на
// бэке (тот же риск, что и в JobParamsPanel.tsx:39-47) — не доверяем форме
// render_modes при чтении.
function sanitizeModes(raw: unknown): Preset[] {
  return Array.isArray(raw)
    ? raw.filter((m): m is Preset => typeof m?.name === "string" && typeof m?.args === "string")
    : [];
}

export default function SettingsView({ state, updatesOpenRequest = 0 }: { state: StoreState; updatesOpenRequest?: number }) {
  const updatesRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (updatesOpenRequest > 0) {
      updatesRef.current?.focus({ preventScroll: true });
      updatesRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
    }
  }, [updatesOpenRequest]);
  const [error, setError] = useState<string | null>(null);
  const s = state.settings;
  const put = (partial: Record<string, unknown>) =>
    api.putSettings(partial).then(() => location.reload()).catch((e: Error) => setError(e.message));

  const rawDevice = s["render_device"];
  const renderDevice = typeof rawDevice === "string" &&
    (["CPU", "GPU"].includes(rawDevice) || rawDevice.startsWith("GPU:")) ? rawDevice : "AUTO";
  const [devices, setDevices] = useState<RenderDevice[] | null>(null);
  const [deviceScanFailed, setDeviceScanFailed] = useState(false);
  useEffect(() => {
    let mounted = true;
    api.getRenderDevices()
      .then((list) => { if (mounted) setDevices(list); })
      .catch(() => { if (mounted) setDeviceScanFailed(true); });
    return () => { mounted = false; };
  }, []);
  const missingDevice = renderDevice.startsWith("GPU:") &&
    !devices?.some((device) => device.value === renderDevice);

  // Список пресетов и путь просмотрщика — свободный текст, который правится
  // по многу символов за раз, а put() перезагружает страницу при успехе, так
  // что сохранять их по каждому onChange (как select/checkbox выше) нельзя —
  // у обеих секций отдельная кнопка "Сохранить".
  const [modes, setModes] = useState<Preset[]>(() => sanitizeModes(s["render_modes"]));
  const updateMode = (i: number, patch: Partial<Preset>) =>
    setModes((list) => list.map((m, idx) => (idx === i ? { ...m, ...patch } : m)));
  const removeMode = (i: number) => setModes((list) => list.filter((_, idx) => idx !== i));
  const addMode = () => setModes((list) => [...list, { name: "", args: "" }]);
  // Пустые имена фильтруются при сохранении: «+ Добавить» → «Сохранить» без
  // ввода дал бы пресет {name:"",args:""}, который в селекте окна задачи
  // сталкивается с опцией-плейсхолдером value="" и дублирует key (находка
  // ревью Task 15). В самом списке пустая строка остаётся — редактировать можно.
  const saveModes = () =>
    put({ render_modes: modes.filter((m) => m.name.trim() !== "") });

  const [viewerApp, setViewerApp] = useState(
    () => (typeof s["viewer_app"] === "string" ? (s["viewer_app"] as string) : ""),
  );
  const saveViewerApp = () => put({ viewer_app: viewerApp });
  const [farmSecret, setFarmSecret] = useState(() => typeof s["farm_secret"] === "string" ? s["farm_secret"] as string : "");
  const [showSecret, setShowSecret] = useState(false);
  const generateSecret = () => {
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    setFarmSecret(Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join(""));
  };

  // Спека 2026-09-21: выбор машин общий для сбора логов и деплоя — один
  // список чекбоксов на обе кнопки; результаты у каждой свои.
  const selfId = typeof s["node_id"] === "string" ? (s["node_id"] as string) : null;
  const machines = machineRows(selfId, state.node, state.peers);
  const [picked, setPicked] = useState<string[]>(() => (selfId ? [selfId] : []));
  const selected = pruneSelection(picked, machines);
  const [logsBusy, setLogsBusy] = useState(false);
  const [logsResult, setLogsResult] = useState<{ path: string; dir: string; results: NodeResult[] } | null>(null);
  const collectLogs = () => {
    setLogsBusy(true); setLogsResult(null);
    api.collectLogs(selected).then(setLogsResult)
      .catch((e: Error) => setError(e.message)).finally(() => setLogsBusy(false));
  };
  const [deployBusy, setDeployBusy] = useState(false);
  const [deployResult, setDeployResult] = useState<{ version: string; results: NodeResult[] } | null>(null);
  const deploy = () => {
    setDeployBusy(true); setDeployResult(null);
    api.deploy(selected).then(setDeployResult)
      .catch((e: Error) => setError(e.message)).finally(() => setDeployBusy(false));
  };
  const resultLine = (r: NodeResult) => (
    <div key={r.node_id} className={`text-xs ${r.ok ? "text-dim" : "text-err"}`}>
      {r.name ?? r.node_id.slice(0, 8)}: {r.ok ? (r.restarting ? t("restarting") : t("resultOk")) : r.error}
    </div>
  );

  const row = "flex items-center justify-between bg-panel border border-border rounded-[14px] px-5 py-4";
  const field = "bg-panel2 border border-border rounded px-3 py-1.5 text-sm";
  const btn = "text-xs px-3 py-1.5 bg-panel2 border border-border rounded shrink-0";
  return (
    <div className="px-9 py-7 max-w-2xl">
      <h1 className="text-[26px] font-bold tracking-tight mb-5">{t("settings")}</h1>
      {error && <div className="mb-3 px-4 py-2 text-sm text-err bg-err/10 border border-err/40 rounded">{t("errorLabel")}: {error}</div>}
      <div className="flex flex-col gap-3">
        <div className={row}>
          <span className="text-sm">{t("language")}</span>
          <select className="bg-panel2 border border-border rounded px-3 py-1.5 text-sm"
                  value={(s["language"] as string) ?? "ru"}
                  onChange={(e) => put({ language: e.target.value })}>
            <option value="ru">Русский</option>
            <option value="en">English</option>
          </select>
        </div>
        <div className={row}>
          <div>
            <div className="text-sm">{t("lowPriority")}</div>
            <div className="text-xs text-dim mt-0.5">{t("gpuNote")}</div>
          </div>
          <input type="checkbox" checked={s["render_low_priority"] !== false}
                 onChange={(e) => put({ render_low_priority: e.target.checked })} />
        </div>
        <div className={row + " flex-wrap gap-x-4 gap-y-2"}>
          <div>
            <label htmlFor="render-device" className="text-sm">{t("renderDevice")}</label>
            <div className="text-xs text-dim mt-0.5">{t("renderDeviceNote")}</div>
            <div className="text-xs text-dim mt-0.5" role="status">
              {deviceScanFailed ? t("renderDeviceScanError") :
                devices === null ? t("renderDeviceLoading") :
                missingDevice ? t("renderDeviceMissingNote") : null}
            </div>
          </div>
          <select id="render-device" className={field + " max-w-full min-w-0"}
                  value={renderDevice} onChange={(e) => put({ render_device: e.target.value })}>
            <option value="AUTO">{t("renderDeviceAuto")}</option>
            <option value="CPU">CPU</option>
            <option value="GPU">{t("renderDeviceGpu")}</option>
            {devices?.map((device) => (
              <option key={device.value} value={device.value}>{device.name} ({device.backend})</option>
            ))}
            {missingDevice && <option value={renderDevice}>{t("renderDeviceMissing")}</option>}
          </select>
        </div>
        <div className={row}>
          <div>
            <div className="text-sm">{t("netOnlineSetting")}</div>
            <div className="text-xs text-dim mt-0.5">{t("netOnlineNote")}</div>
          </div>
          <Toggle size="md" tone="ok" checked={s["net_online"] !== false}
                  label={t("onlineSuffix")}
                  onChange={(v) => put({ net_online: v })} />
        </div>
        <div className="bg-panel border border-border rounded-[14px] px-5 py-4">
          <div className="text-sm mb-2">{t("farmSecretLabel")}</div>
          <div className={`text-xs mb-2 ${s["farm_secret"] ? "text-ok" : "text-warn"}`}>
            {s["farm_secret"] ? t("farmProtected") : t("farmUnprotected")}
          </div>
          <div className="flex items-center gap-2">
            <input aria-label={t("farmSecretLabel")} type={showSecret ? "text" : "password"}
                   className={field + " min-w-0 flex-1 font-mono"} value={farmSecret}
                   autoComplete="off" spellCheck={false} maxLength={256}
                   onChange={(e) => setFarmSecret(e.target.value)} />
            <button className={btn} onClick={() => setShowSecret((v) => !v)}>{t(showSecret ? "hideSecret" : "showSecret")}</button>
          </div>
          <div className="text-xs text-dim mt-2">{t("farmSecretNote")}</div>
          <div className="flex gap-2 mt-3">
            <button className={btn} onClick={generateSecret}>{t("generateSecret")}</button>
            <button className={btn} onClick={() => put({ farm_secret: farmSecret })}>{t("save")}</button>
          </div>
        </div>
        <div className="bg-panel border border-border rounded-[14px] px-5 py-4">
          <div className="flex items-center justify-between mb-3">
            <span className="text-sm">{t("blenderVersions")}</span>
            <button onClick={() => api.scanBlenders().then(() => location.reload()).catch((e: Error) => setError(e.message))}
                    className="text-xs px-3 py-1.5 bg-panel2 border border-border rounded">
              {t("rescan")}
            </button>
          </div>
          {state.blenders.map((b) => (
            <div key={b.id} className="flex justify-between text-sm py-1">
              <span className="text-accent">{b.version}</span>
              <span className="text-dim text-xs">{b.path}</span>
            </div>
          ))}
          {state.blenders.length === 0 && (
            <div className="text-err text-sm">{t("noBlenders")}</div>
          )}
        </div>
        <div className={row}>
          <div className="flex-1 mr-4">
            <div className="text-sm mb-1.5">{t("viewerAppLabel")}</div>
            <input className={field + " w-full font-mono"} value={viewerApp} spellCheck={false}
                   placeholder="C:\path\to\viewer.exe"
                   onChange={(e) => setViewerApp(e.target.value)} />
            <div className="text-xs text-dim mt-1">{t("viewerAppNote")}</div>
          </div>
          <button onClick={saveViewerApp} className={btn}>{t("save")}</button>
        </div>
        <div className="bg-panel border border-border rounded-[14px] px-5 py-4">
          <div className="flex items-center justify-between mb-3">
            <span className="text-sm">{t("launchModesSection")}</span>
            <div className="flex items-center gap-2">
              <button onClick={addMode} className={btn}>{t("addPreset")}</button>
              <button onClick={saveModes} className={btn}>{t("save")}</button>
            </div>
          </div>
          {modes.length === 0 && <div className="text-dim text-sm">{t("noPresets")}</div>}
          <div className="flex flex-col gap-2">
            {modes.map((m, i) => {
              const blocked = findBlockedFlag(m.args);
              return (
                <div key={i} className="flex flex-col gap-1">
                  <div className="flex items-center gap-2">
                    <input className={field + " w-36"} value={m.name}
                           placeholder={t("presetNamePlaceholder")}
                           onChange={(e) => updateMode(i, { name: e.target.value })} />
                    <input className={field + " flex-1 font-mono"} value={m.args} spellCheck={false}
                           placeholder="--cycles-device OPTIX"
                           onChange={(e) => updateMode(i, { args: e.target.value })} />
                    <button onClick={() => removeMode(i)} className={btn}>{t("del")}</button>
                  </div>
                  {blocked && (
                    <div className="text-xs text-warn pl-1">
                      {t("presetBlockedFlag").replace("{flag}", blocked)}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
        <div className="bg-panel border border-border rounded-[14px] px-5 py-4 flex flex-col gap-3">
          <span className="text-sm">{t("diagSection")}</span>
          <div className="flex items-center justify-between">
            <div>
              <div className="text-sm">{t("debugLogLabel")}</div>
              <div className="text-xs text-dim mt-0.5">{t("debugLogNote")}</div>
            </div>
            <Toggle size="md" tone="ok" checked={s["debug_log"] === true}
                    label="" onChange={(v) => put({ debug_log: v })} />
          </div>
          <div className="border-t border-border pt-3">
            <div className="text-sm">{t("collectLogsLabel")}</div>
            <div className="text-xs text-dim mt-0.5 mb-2">{t("collectLogsNote")}</div>
            <MachinePicker rows={machines} selected={selected} onChange={setPicked}
                           disabled={logsBusy || deployBusy} />
            <div className="flex items-center gap-2 mt-3">
              <button onClick={collectLogs} className={btn}
                      disabled={logsBusy || deployBusy || selected.length === 0}>
                {logsBusy ? t("collecting") : t("collectLogsBtn")}
              </button>
              {logsResult && (
                <>
                  <span className="text-xs text-dim font-mono truncate" title={logsResult.path}>
                    {logsResult.path}
                  </span>
                  <button onClick={() => native()?.open_path(logsResult.dir)} className={btn}>
                    {t("openFolder")}
                  </button>
                </>
              )}
            </div>
            {logsResult && <div className="mt-2 flex flex-col gap-0.5">{logsResult.results.map(resultLine)}</div>}
          </div>
        </div>
        <div ref={updatesRef} tabIndex={-1} role="region" aria-label={t("updateSection")}
          className="bg-panel border border-border rounded-[14px] px-5 py-4 flex flex-col gap-3 scroll-mt-7 focus:outline-none">
          <span className="text-sm">{t("updateSection")} · v{state.node?.app_version ?? "…"}</span>
          <UpdateSettings state={state} onPreferenceChange={put} onError={(e) => setError(e.message)} />
          <div>
            <div className="text-sm">{t("deployLabel")}</div>
            <div className="text-xs text-dim mt-0.5 mb-2">{t("deployNote")}</div>
            <div className="flex items-center gap-2">
              <button onClick={deploy} className={btn}
                      disabled={deployBusy || logsBusy || selected.length === 0}>
                {deployBusy ? t("deploying") : t("deployBtn")}
              </button>
              {deployResult && <span className="text-xs text-dim">v{deployResult.version}</span>}
            </div>
            {deployResult && <div className="mt-2 flex flex-col gap-0.5">{deployResult.results.map(resultLine)}</div>}
          </div>
        </div>
        <div className="text-dim text-[11.5px] mt-4">
          OctoRender v{state.node?.app_version ?? "…"}
        </div>
      </div>
    </div>
  );
}
