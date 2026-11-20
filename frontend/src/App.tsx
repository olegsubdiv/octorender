import { useState } from "react";
import { useAppState } from "./store";
import { t, setLang, getLang } from "./strings";
import { farmWorkers } from "./worker-list";
import WorkerListTrigger from "./components/WorkerListTrigger";
import QueueView from "./views/QueueView";
import WorkersView from "./views/WorkersView";
import SettingsView from "./views/SettingsView";
import InfoPopover from "./components/InfoPopover";

export type Tab = "queue" | "workers" | "settings";

const IconQueue = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
    <rect x="2" y="2.5" width="12" height="3" rx="1.2" fill="currentColor" />
    <rect x="2" y="7" width="12" height="3" rx="1.2" fill="currentColor" opacity="0.65" />
    <rect x="2" y="11.5" width="8" height="3" rx="1.2" fill="currentColor" opacity="0.35" />
  </svg>
);
const IconWorkers = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
    <rect x="1.5" y="2.5" width="13" height="8.5" rx="1.5" stroke="currentColor" strokeWidth="1.4" />
    <path d="M5.5 14h5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
  </svg>
);
const IconSettings = () => (
  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
    <circle cx="8" cy="8" r="2.2" stroke="currentColor" strokeWidth="1.4" />
    <path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M12.6 3.4l-1.4 1.4M4.8 11.2l-1.4 1.4"
          stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
  </svg>
);

export default function App() {
  const state = useAppState();
  const [tab, setTab] = useState<Tab>("queue");
  const [updatesOpenRequest, setUpdatesOpenRequest] = useState(0);
  const [, force] = useState(0);
  // B40: свёрнутый сайдбар — только иконки; выбор переживает перезапуск.
  // localStorage под try — апдейтер setState обязан быть чистым, а запись
  // не должна уронить переключение, если хранилище недоступно.
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem("sidebar_collapsed") === "1"; }
    catch { return false; }
  });
  // Task 3: якорь инфо-поповера «i» в развёрнутой плашке «Сеть»
  const [netInfoAnchor, setNetInfoAnchor] = useState<HTMLElement | null>(null);
  const toggleSidebar = () => {
    const next = !collapsed;
    try { localStorage.setItem("sidebar_collapsed", next ? "1" : "0"); } catch { /* некритично */ }
    setCollapsed(next);
  };
  const lang = (state.settings["language"] as "ru" | "en") ?? "ru";
  if (lang !== getLang()) { setLang(lang); force((n) => n + 1); }

  const items: Array<[Tab, string, () => React.JSX.Element]> = [
    ["queue", t("queue"), IconQueue],
    ["workers", t("workers"), IconWorkers],
    ["settings", t("settings"), IconSettings],
  ];

  const netOnline = state.settings["net_online"] !== false;
  const onlineWorkers = farmWorkers(state);
  const renderingWorkers = onlineWorkers.filter((w) => w.phase === "rendering");
  const onlineCount = onlineWorkers.length;
  const renderingCount = renderingWorkers.length;
  const nodeName = state.node?.name ?? "…";

  return (
    <div className="flex h-screen">
      <aside className={`${collapsed ? "w-[64px] px-2" : "w-[232px] px-3.5"} shrink-0
                         flex flex-col gap-2 py-5 bg-[#111014] border-r border-border
                         transition-[width] duration-200`}>
        <div className={`flex items-center gap-2.5 pb-5 ${collapsed ? "justify-center px-0" : "px-2.5"}`}>
          <img src="/octorender.png" alt="OctoRender"
               className="w-8 h-8 rounded-[9px] shrink-0 object-contain" />
          {!collapsed && (
            <div className="flex flex-col gap-px">
              <span className="text-[13px] font-bold tracking-[0.04em]">OCTORENDER</span>
              <span className="text-[10.5px] text-dim">{t("localFarm")}</span>
              {/* версия под подписью — чтобы на любой машине фермы было видно,
                  какая сборка стоит (запрос 2026-09-21) */}
              <span className="text-[10px] text-dim/70 font-mono">
                v{state.node?.app_version ?? "…"}
              </span>
            </div>
          )}
        </div>
        <nav className="flex flex-col gap-1">
          {items.map(([key, label, Icon]) => (
            <button key={key} onClick={() => { setTab(key); setUpdatesOpenRequest(0); }}
              title={collapsed ? label : undefined} aria-label={label}
              className={`relative flex items-center gap-3 py-2.5 rounded-[10px]
                          text-[13.5px] text-left transition-colors ${
                collapsed ? "justify-center px-0" : "px-3"} ${
                tab === key
                  ? "font-semibold text-soft bg-gradient-to-r from-accent/15 to-accent/5"
                  : "font-medium text-mid hover:text-text hover:bg-white/[0.04]"}`}>
              {tab === key && (
                <span className="absolute left-0 top-2 bottom-2 w-[3px] rounded-sm bg-accent" />
              )}
              <Icon />
              {!collapsed && <span className="flex-1">{label}</span>}
              {!collapsed && key === "workers" && netOnline && (
                <span className="text-[11px] font-semibold text-ok bg-ok/10
                                 px-1.5 py-px rounded-full tabular-nums">{onlineCount}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="flex-1" />
        <button onClick={toggleSidebar}
                title={collapsed ? t("sidebarExpand") : t("sidebarCollapse")}
                aria-label={collapsed ? t("sidebarExpand") : t("sidebarCollapse")}
                className={`flex items-center gap-3 py-2 rounded-[10px] text-mid
                            hover:text-text hover:bg-white/[0.04] transition-colors
                            ${collapsed ? "justify-center px-0" : "px-3"}`}>
          <svg width="14" height="14" viewBox="0 0 14 14" fill="none"
               className={collapsed ? "rotate-180" : ""}>
            <path d="M8.5 3L4.5 7l4 4M11 3L7 7l4 4" stroke="currentColor"
                  strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          {!collapsed && <span className="text-[12.5px]">{t("sidebarCollapse")}</span>}
        </button>
        {state.updates?.release && (
          <button type="button"
            aria-label={`${t("updateSection")}: ${t("updateAvailable")} v${state.updates.release.version}`}
            title={`${t("updateAvailable")} v${state.updates.release.version}`}
            onClick={() => { setTab("settings"); setUpdatesOpenRequest((value) => value + 1); }}
            className={`flex items-center gap-3 rounded-[12px] border border-accent/20
              bg-accent/10 text-soft hover:bg-accent/20 hover:border-accent/40 transition-colors
              focus-visible:outline-2 focus-visible:outline-accent shrink-0
              ${collapsed ? "justify-center py-3" : "px-3 py-2.5 text-left"}`}>
            <svg aria-hidden width="18" height="18" viewBox="0 0 20 20" fill="none" className="shrink-0">
              <path d="M10 12V3m-3.5 3.5L10 3l3.5 3.5M4 12v3.5A1.5 1.5 0 0 0 5.5 17h9a1.5 1.5 0 0 0 1.5-1.5V12"
                stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            {!collapsed && <span className="flex flex-col min-w-0">
              <span className="text-[12.5px] font-semibold">{t("updateSection")}</span>
              <span className="text-[10.5px] text-dim truncate">v{state.updates.release.version}</span>
            </span>}
          </button>
        )}
        {collapsed ? (
          <div className="rounded-[12px] bg-panel2 border border-border py-2.5
                          flex flex-col items-center gap-2"
               title={t("netLabel")}>
            {netOnline ? (
              <>
                <WorkerListTrigger workers={onlineWorkers} label={`${onlineCount} ${t("onlineSuffix")}`}
                      className="flex items-center gap-1 text-[11.5px] text-hi tabular-nums">
                  <span className="w-[7px] h-[7px] rounded-full bg-ok" />{onlineCount}
                </WorkerListTrigger>
                <WorkerListTrigger workers={renderingWorkers} label={`${renderingCount} ${t("renderingSuffix")}`}
                      className="flex items-center gap-1 text-[11.5px] text-hi tabular-nums">
                  <span className="w-[7px] h-[7px] rounded-full bg-accent" />{renderingCount}
                </WorkerListTrigger>
              </>
            ) : (
              <span className="w-[7px] h-[7px] rounded-full bg-dim" title={t("localMode")} />
            )}
          </div>
        ) : (
          <div className="rounded-[12px] bg-panel2 border border-border p-3 flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <span className="text-[10.5px] font-semibold tracking-[0.08em] uppercase text-dim">
                {t("netLabel")}
              </span>
              <button
                onClick={(e) => setNetInfoAnchor(netInfoAnchor ? null : e.currentTarget)}
                title={t("netInfoAria")} aria-label={t("netInfoAria")}
                aria-expanded={netInfoAnchor != null}
                className="w-4 h-4 rounded-full border border-white/15 text-dim
                           hover:text-hi hover:border-white/30 transition
                           flex items-center justify-center text-[10px] font-semibold
                           leading-none shrink-0">
                i
              </button>
            </div>
            {netOnline ? (
              <>
                <WorkerListTrigger workers={onlineWorkers} label={`${onlineCount} ${t("onlineSuffix")}`} className="flex items-center gap-2 text-[12.5px] text-hi">
                  <span className="w-[7px] h-[7px] rounded-full bg-ok" />
                  {onlineCount} {t("onlineSuffix")}
                </WorkerListTrigger>
                <WorkerListTrigger workers={renderingWorkers} label={`${renderingCount} ${t("renderingSuffix")}`} className="flex items-center gap-2 text-[12.5px] text-hi">
                  <span className="w-[7px] h-[7px] rounded-full bg-accent" />
                  {renderingCount} {t("renderingSuffix")}
                </WorkerListTrigger>
              </>
            ) : (
              <div className="flex items-center gap-2 text-[12.5px] text-hi">
                <span className="w-[7px] h-[7px] rounded-full bg-dim" />
                {t("localMode")}
              </div>
            )}
          </div>
        )}
        {netInfoAnchor && (
          <InfoPopover anchor={netInfoAnchor} title={t("netInfoTitle")}
                       body={t("netInfoBody")} onClose={() => setNetInfoAnchor(null)} />
        )}
        <div className={`flex items-center gap-2.5 py-1.5 ${collapsed ? "justify-center px-0" : "px-2.5"}`}
             title={collapsed ? nodeName : undefined}>
          <div className="w-[26px] h-[26px] rounded-full bg-[#26242b] flex items-center
                          justify-center text-[11px] font-bold text-soft uppercase shrink-0">
            {nodeName.slice(0, 1)}
          </div>
          {!collapsed && <span className="text-[12.5px] text-hi truncate">{nodeName}</span>}
          {!collapsed && (
            <span className={`w-1.5 h-1.5 rounded-full ml-auto shrink-0 ${
              state.connected ? "bg-ok" : "bg-err"}`} />
          )}
        </div>
      </aside>
      <main className="flex-1 min-w-0 overflow-y-auto">
        {!state.connected && (
          <div className="bg-err/15 text-err text-sm px-6 py-2">{t("offlineBanner")}</div>
        )}
        {tab === "queue" && <QueueView state={state} />}
        {tab === "workers" && <WorkersView state={state} />}
        {tab === "settings" && <SettingsView state={state} updatesOpenRequest={updatesOpenRequest} />}
      </main>
    </div>
  );
}
