import ConfirmPopover from "./ConfirmPopover";
import { t } from "../strings";

/**
 * Тонкая обёртка над ConfirmPopover с текущими текстами и danger-стилем
 * (Task 12): вся логика позиционирования/портала/Escape/клика-вне теперь
 * живёт в ConfirmPopover.tsx, здесь только фиксированные тексты удаления —
 * поведение на карточке не изменилось.
 */
export default function DeleteConfirmPopover({ anchor, preferAbove, explanation, onCancel, onConfirm, mode = "delete" }: {
  anchor: HTMLElement;
  preferAbove: boolean;
  explanation: string;
  onCancel: () => void;
  onConfirm: () => void;
  mode?: "delete" | "hide";
}) {
  return (
    <ConfirmPopover
      anchor={anchor}
      preferAbove={preferAbove}
      title={mode === "hide" ? t("hideConfirmTitle") : t("delConfirmTitle")}
      explanation={explanation}
      confirmLabel={mode === "hide" ? t("hide") : t("del")}
      danger
      onCancel={onCancel}
      onConfirm={onConfirm}
    />
  );
}
