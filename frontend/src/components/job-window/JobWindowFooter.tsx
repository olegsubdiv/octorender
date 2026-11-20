import { useRef, useState } from "react";
import { api } from "../../api";
import { native } from "../../native";
import { t } from "../../strings";
import type { Job, JobPaths } from "../../types";
import { canRetry, trashAction } from "./gates";
import Toggle from "../Toggle";
import DeleteConfirmPopover from "../DeleteConfirmPopover";

const ghostBtn = "h-[38px] px-3.5 rounded-[10px] border border-white/10 text-[13px] font-semibold " +
  "text-mid hover:text-hi hover:bg-white/5 transition disabled:opacity-40 " +
  "disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-mid";
// Тот же градиент-примитив, что и «Сохранить» в JobEditModal.tsx:119 — единственная
// существующая в кодовой базе кнопка-подтверждение формы задачи
const primaryBtn = "h-[38px] px-4 rounded-[10px] text-[13px] font-bold text-[#1a120b] " +
  "bg-gradient-to-br from-accent to-accent2 disabled:opacity-40 disabled:cursor-not-allowed";

export default function JobWindowFooter({ job, canEdit, dirty, busy, settings, paths, selfNodeId, onSave, onClose, onError }: {
  job: Job;
  canEdit: boolean;
  dirty: boolean;
  busy: boolean;
  settings: Record<string, unknown>;
  // B10: единственный запрос api.jobPaths на всё окно живёт в JobWindow
  // (Task 12 round 2 — было по независимому опросу в футере и мониторе,
  // Minor из ревью) и опрашивается там при маунте/смене job.id; кнопки
  // неактивны, пока paths ещё не загружен либо нужное поле в нём null.
  paths: JobPaths | null;
  selfNodeId: string | null;
  onSave: (anchor?: HTMLElement) => void;
  onClose: (anchor?: HTMLElement) => void;
  onError: (e: Error) => void;
}) {
  const openBlend = () => { if (paths?.blend_path) native()?.open_path(paths.blend_path).catch(onError); };
  const openOutputFolder = () => {
    if (paths?.output_dir) native()?.open_path(paths.output_dir).catch(onError);
  };
  const viewerApp = typeof settings["viewer_app"] === "string" ? settings["viewer_app"] : "";
  const openLastFrame = () => {
    if (!paths?.last_frame) return;
    // заданный settings.viewer_app — открыть именно им, иначе системным
    // ассоциированным приложением (тем же open_path, что и остальные кнопки)
    if (viewerApp) native()?.open_with(viewerApp, paths.last_frame).catch(onError);
    else native()?.open_path(paths.last_frame).catch(onError);
  };

  const delRef = useRef<HTMLButtonElement>(null);
  const [confirmDel, setConfirmDel] = useState(false);
  // корзина на чужой DONE скрывает задачу локально вместо глобального удаления
  const action = trashAction(job, selfNodeId);
  const del = () => {
    setConfirmDel(false);
    (action === "hide" ? api.hideJob(job.id) : api.deleteJob(job.id))
      .then(() => onClose()).catch(onError);
  };

  return (
    <div className="px-[22px] py-[13px] border-t border-white/10 bg-panel
                    flex items-center gap-2.5 shrink-0">
      <button onClick={openBlend} disabled={!paths?.blend_path} className={ghostBtn}>
        {t("openBlend")}
      </button>
      <button onClick={openOutputFolder} disabled={!paths?.output_dir} className={ghostBtn}>
        {t("outputFolder")}
      </button>
      <button onClick={openLastFrame} disabled={!paths?.last_frame} className={ghostBtn}>
        {t("lastFrame")}
      </button>

      <div className="flex-1" />

      {canEdit && (
        <>
          <Toggle size="md" checked={job.enabled} label={t("enabled")}
                  onChange={(v) => api.setJobEnabled(job.id, v).catch(onError)} />
          {canRetry(job) && (
            <button onClick={() => api.retryJob(job.id).catch(onError)} className={ghostBtn}>
              {t("retry")}
            </button>
          )}
        </>
      )}
      {/* Корзина живёт вне гейта canEdit: на чужой DONE canEdit === false, но
          скрыть локально можно — trashAction уже сам решает delete/hide. */}
      {(canEdit || action === "hide") && (
        <>
          <button ref={delRef} onClick={() => setConfirmDel(true)} className={ghostBtn}>
            {action === "hide" ? t("hide") : t("del")}
          </button>
          {confirmDel && delRef.current && (
            <DeleteConfirmPopover
              anchor={delRef.current}
              preferAbove
              mode={action}
              explanation={action === "hide" ? t("hideConfirmExplanation")
                : job.status === "RENDERING" ? t("delConfirmActive") : t("delConfirmQueue")}
              onCancel={() => setConfirmDel(false)}
              onConfirm={del}
            />
          )}
        </>
      )}

      <button onClick={(e) => onClose(e.currentTarget)} className={ghostBtn}>{t("close")}</button>

      {canEdit && (
        <button onClick={(e) => onSave(e.currentTarget)} disabled={!dirty || busy} className={primaryBtn}>
          {t("save")}
        </button>
      )}
    </div>
  );
}
