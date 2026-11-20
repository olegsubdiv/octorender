import { useLayoutEffect, useRef, useState } from "react";

const GAP = 10;          // зазор между кнопкой и поповером
const EST_HEIGHT = 132;  // оценка высоты для решения о флипе вверх

export type Pos = { left: number; top?: number; bottom?: number; above: boolean; arrowLeft: number };

export function computePos(anchor: HTMLElement, preferAbove: boolean, width: number): Pos {
  const r = anchor.getBoundingClientRect();
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  // по горизонтали: правый край поповера у правого края кнопки (+6px), с
  // прижимом к вьюпорту; стрелка потом целится в центр кнопки
  let left = r.right + 6 - width;
  left = Math.max(8, Math.min(left, vw - width - 8));
  // вверх — если так просили (активная задача в hero) или снизу не помещается
  const above = preferAbove || r.bottom + GAP + EST_HEIGHT > vh;
  const arrowCenter = r.left + r.width / 2;
  const arrowLeft = Math.max(14, Math.min(arrowCenter - left - 5, width - 24));
  return above
    ? { left, bottom: vh - r.top + GAP, above, arrowLeft }
    : { left, top: r.bottom + GAP, above, arrowLeft };
}

/** Позиция у якоря + закрытие по Escape/клику-вне/скроллу-пересчёту —
 *  общая механика всех поповеров (вынесена из ConfirmPopover 1:1). */
export function usePopoverPosition(
  anchor: HTMLElement, preferAbove: boolean, width: number, onClose: () => void,
) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<Pos | null>(null);
  useLayoutEffect(() => {
    const update = () => setPos(computePos(anchor, preferAbove, width));
    update();
    // карточки очереди прокручиваются — пересчитываем при скролле/ресайзе
    window.addEventListener("scroll", update, true);
    window.addEventListener("resize", update);
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (ref.current?.contains(target) || anchor.contains(target)) return;
      onClose();
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("mousedown", onDown, true);
    document.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("scroll", update, true);
      window.removeEventListener("resize", update);
      document.removeEventListener("mousedown", onDown, true);
      document.removeEventListener("keydown", onKey);
    };
  }, [anchor, preferAbove, width, onClose]);
  return { ref, pos };
}
