import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, RefObject } from "react";
import { basename, reorderSortValue, sortedJobs, spreadBetween } from "../format";
import type { Job, NetContext } from "../types";
import { api } from "../api";
import { t } from "../strings";
import { pluralRu } from "../net-ui";
import { dropNeighborIndices, groupByAdjacency, resolveDropBounds } from "./bundle-groups";
import { bundleIndex, bundleMembers } from "./job-window/bundle";
import JobCard from "./JobCard";

const GAP = 12; // соответствует flex gap-3 (0.75rem) между карточками
const EASE = "cubic-bezier(0.22, 1, 0.36, 1)"; // ease-out-quart
const SHIFT_MS = 200;
const DRAG_THRESHOLD = 5; // px до старта перетаскивания — отличаем клик от драга

const reduceMotion = () =>
  typeof window !== "undefined" &&
  window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

type RowRect = { id: string; top: number; height: number; center: number };

type Drag = {
  id: string;
  from: number; // индекс в ordered на момент захвата
  dy: number; // смещение курсора по Y от точки захвата
  to: number; // целевой индекс вставки в ordered
  overActive: boolean; // курсор над панелью текущего рендера («рендерить следующим»)
  unit: number; // высота перетаскиваемой карточки + GAP — на столько расступаются соседи
};

// FLIP-приземление: offsets — инверс-смещения от старой позиции к новой
type Flip = { offsets: Record<string, number>; animating: boolean };

// --- Task 10 (этап B): гармошка связки и групповой drag ---------------------
// НОВЫЙ, отдельный от одиночного drag механизм: своя геометрия (по блокам
// групп, а не по отдельным карточкам), свои refs/state, привязан к
// pointerDown ТОЛЬКО на заголовке рамки связки. Намеренно НЕ переиспользует
// FLIP — спека прямо требует «БЕЗ анимации карточек», только простой
// «призрак» заголовка за курсором + линия вставки (см. onGroupHeaderPointer*
// ниже и рендер BundleDragGhost).
type GroupRow = { top: number; bottom: number; center: number };
type GroupDrag = {
  bundleId: string; fromIndex: number; dy: number; to: number; label: string;
  originTop: number; originLeft: number; width: number; rows: GroupRow[];
};

/**
 * Перетаскивание карточек очереди: плашка поднимается и едет под курсором,
 * остальные живо расступаются, открывая слот вставки.
 *
 * Приземление — FLIP: новый порядок применяется СРАЗУ, затем карточки
 * инверс-трансформом возвращаются на снятые позиции и переезжают к нулю.
 * Прошлая схема (доводить плашку к вычисленному слоту и коммитить порядок по
 * таймеру) давала подскок: sort_order прилетал по WebSocket раньше таймера и
 * перестраивал список посреди анимации, а вычисленная цель расходилась с
 * реальной вёрсткой при изменившихся высотах карточек. FLIP берёт позиции
 * измерением, поэтому разойтись с вёрсткой не может.
 */
export default function SortableJobList({
  jobs, onOpen, onError, ownerName, activeSortOrder, activePanelRef, net, allJobs,
}: {
  jobs: Job[];
  onOpen: (id: string) => void;
  onError: (e: Error) => void;
  ownerName: (job: Job) => string | null;
  activeSortOrder: number | null;
  activePanelRef: RefObject<HTMLDivElement | null>;
  net?: NetContext;
  // Task 10: полный снапшот задач (state.jobs) для чипа «k/n» на карточке —
  // связка считается по ВСЕМ живым участникам (bundleMembers), а не только по
  // видимым в этом списке (`jobs` здесь — уже только «свои» pending-задачи).
  // Опционально: без него чип просто не рисуется, обводка гармошки не зависит
  // (та использует только локальную смежность в `ordered`).
  allJobs?: Job[];
}) {
  // оптимистичные sort_order: держим до тех пор, пока WS не принесёт то же
  // значение от сервера (тогда снимаем — см. эффект ниже)
  const [override, setOverride] = useState<Record<string, number>>({});
  const [drag, setDrag] = useState<Drag | null>(null);
  const [flip, setFlip] = useState<Flip | null>(null);

  const ordered = useMemo(() => {
    const patched = jobs.map((j) =>
      override[j.id] != null ? { ...j, sort_order: override[j.id] } : j);
    return sortedJobs(patched);
  }, [jobs, override]);

  const rowEls = useRef(new Map<string, HTMLElement>());
  const pending = useRef<
    { id: string; index: number; startX: number; startY: number;
      rects: RowRect[]; moved: boolean } | null>(null);
  // зеркало drag-состояния: pointerup может сработать до ре-рендера последнего
  // pointermove, поэтому целевой индекс читаем из ref, а не из замыкания
  const dragRef = useRef<Drag | null>(null);
  // позиции ДО перестановки (снимок «First» для FLIP)
  const flipFrom = useRef<Map<string, number> | null>(null);

  // --- Task 10: гармошка связки и групповой drag (НОВОЕ, поверх существующего,
  // ничего выше по файлу не меняет и не читает состояние одиночного drag) ---
  // Блоки гармошки — чистая функция от `ordered` (тот же порядок, что видит
  // одиночный drag); groupStarts — абсолютный индекс первой карточки блока в
  // `ordered`, нужен, чтобы прокинуть карточкам ровно тот же `i`, что и раньше.
  const groups = useMemo(() => groupByAdjacency(ordered), [ordered]);
  const groupStarts = useMemo(() => {
    const starts: number[] = [];
    let acc = 0;
    for (const g of groups) { starts.push(acc); acc += g.jobs.length; }
    return starts;
  }, [groups]);
  const groupFrameRefs = useRef(new Map<string, HTMLElement>());
  const setGroupFrame = (bundleId: string) => (el: HTMLElement | null) => {
    if (el) groupFrameRefs.current.set(bundleId, el);
    else groupFrameRefs.current.delete(bundleId);
  };
  // чип «k/n» карточки — по ВСЕМ живым участникам связки (allJobs), не по
  // локальной смежности (groups); тот же bundleIndex, что и в шапке окна.
  const bundleBadge = (job: Job): { k: number; n: number } | undefined => {
    if (!job.bundle_id || !allJobs) return undefined;
    const idx = bundleIndex(job, bundleMembers(allJobs, job));
    return idx.n >= 2 ? idx : undefined;
  };

  const groupPending = useRef<
    { bundleId: string; fromIndex: number; startY: number; rows: GroupRow[] } | null>(null);
  const groupDragRef = useRef<GroupDrag | null>(null);
  const [groupDrag, setGroupDrag] = useState<GroupDrag | null>(null);

  // измеряем рамки блоков (группа — по её обёртке, одиночка — по её же
  // карточке из rowEls, читаем существующую карту, ничего в ней не меняя)
  const groupRow = (gi: number): GroupRow => {
    const g = groups[gi];
    const el = g.bundleId ? groupFrameRefs.current.get(g.bundleId) : rowEls.current.get(g.jobs[0].id);
    const r = el?.getBoundingClientRect();
    return { top: r?.top ?? 0, bottom: r?.bottom ?? 0, center: r ? r.top + r.height / 2 : 0 };
  };

  const onGroupHeaderPointerDown = (e: ReactPointerEvent, bundleId: string, fromIndex: number, label: string) => {
    if (e.button !== 0) return;
    const rows = groups.map((_, gi) => groupRow(gi));
    const headerRect = (e.currentTarget as HTMLElement).getBoundingClientRect();
    groupPending.current = { bundleId, fromIndex, startY: e.clientY, rows };
    const next: GroupDrag = {
      bundleId, fromIndex, dy: 0, to: fromIndex, label, rows,
      originTop: headerRect.top, originLeft: headerRect.left, width: headerRect.width,
    };
    groupDragRef.current = next;
    setGroupDrag(next);
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };

  const onGroupHeaderPointerMove = (e: ReactPointerEvent) => {
    const p = groupPending.current;
    if (!p) return;
    const dy = e.clientY - p.startY;
    const center = p.rows[p.fromIndex].center + dy;
    let to = p.fromIndex;
    for (let i = p.fromIndex + 1; i < p.rows.length; i++) {
      if (center > p.rows[i].center) to = i; else break;
    }
    for (let i = p.fromIndex - 1; i >= 0; i--) {
      if (center < p.rows[i].center) to = i; else break;
    }
    const next: GroupDrag = { ...groupDragRef.current!, dy, to };
    groupDragRef.current = next;
    setGroupDrag(next);
  };

  // Отпускание: новая позиция блока — между какими задачами уронили;
  // sort_order всех участников — spreadBetween (векторизация sortOrderBetween,
  // см. format.ts) между соседями в списке БЕЗ перетаскиваемого блока, взаимный
  // порядок участников сохраняется. Рассылка — ПОСЛЕДОВАТЕЛЬНЫЕ api.patchJob,
  // как того требует спека (не батч).
  const onGroupHeaderPointerUp = (e: ReactPointerEvent) => {
    const p = groupPending.current;
    if (!p) return;
    try { (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId); } catch { /* уже отпущен */ }
    groupPending.current = null;
    const d = groupDragRef.current;
    groupDragRef.current = null;
    setGroupDrag(null);
    if (!d || d.to === p.fromIndex) return; // никуда не переставили

    const draggedGroup = groups[p.fromIndex];
    // resolveDropBounds — та же функция (и та же арифметика), что рисует
    // линию вставки в BundleDragGhost: границы вставки не могут разойтись
    // с призраком, потому что считаются в одном месте (round 2 ревью —
    // раньше здесь была отдельная, ошибочная на единицу формула).
    const { prev, next: nextJob } = resolveDropBounds(groups, p.fromIndex, d.to);
    const values = spreadBetween(prev?.sort_order, nextJob?.sort_order, draggedGroup.jobs.length);
    const patches = draggedGroup.jobs.map((j, i) => ({ id: j.id, sortOrder: values[i] }));

    setOverride((o) => {
      const next = { ...o };
      for (const p2 of patches) next[p2.id] = p2.sortOrder;
      return next;
    });
    (async () => {
      for (const p2 of patches) {
        try { await api.patchJob(p2.id, { sort_order: p2.sortOrder }); } catch (err) { onError(err as Error); }
      }
    })();
  };

  const onGroupHeaderPointerCancel = () => {
    groupPending.current = null;
    groupDragRef.current = null;
    setGroupDrag(null);
  };
  // --- конец блока Task 10 (продолжение — в JSX ниже и в самом низу файла) --

  // снять оптимистичный override, когда сервер подтвердил точное значение
  useEffect(() => {
    setOverride((o) => {
      let changed = false;
      const next = { ...o };
      for (const j of jobs) {
        if (next[j.id] != null && j.sort_order === next[j.id]) {
          delete next[j.id];
          changed = true;
        }
      }
      return changed ? next : o;
    });
  }, [jobs]);

  // FLIP-шаг 1: список уже перерисован в новом порядке — измеряем «Last» и
  // раскладываем карточки обратно по «First» инверс-трансформом
  useLayoutEffect(() => {
    const first = flipFrom.current;
    if (!first) return;
    flipFrom.current = null;
    if (reduceMotion()) return;
    const offsets: Record<string, number> = {};
    rowEls.current.forEach((el, id) => {
      const before = first.get(id);
      if (before == null) return;
      const delta = before - el.getBoundingClientRect().top;
      if (delta) offsets[id] = delta;
    });
    if (Object.keys(offsets).length) setFlip({ offsets, animating: false });
  });

  // FLIP-шаг 2: со следующего кадра включаем переход и едем к нулю
  useLayoutEffect(() => {
    if (!flip || flip.animating) return;
    const raf = requestAnimationFrame(() =>
      setFlip((f) => (f && !f.animating ? { ...f, animating: true } : f)));
    return () => cancelAnimationFrame(raf);
  }, [flip]);

  // FLIP-шаг 3: анимация отыграла — снимаем трансформы совсем
  useEffect(() => {
    if (!flip?.animating) return;
    const t = setTimeout(() => setFlip(null), SHIFT_MS);
    return () => clearTimeout(t);
  }, [flip]);

  const setRow = (id: string) => (el: HTMLElement | null) => {
    if (el) rowEls.current.set(id, el);
    else rowEls.current.delete(id);
  };

  const highlightActive = (on: boolean) => {
    activePanelRef.current?.classList.toggle("queue-drop-active", on);
  };

  const onPointerDown = (e: ReactPointerEvent, id: string, index: number) => {
    if (e.button !== 0) return; // только основная кнопка
    if ((e.target as HTMLElement).closest("button")) return; // кнопки внутри карточки — их клики
    const snapshot = ordered.map((j) => {
      const r = rowEls.current.get(j.id)!.getBoundingClientRect();
      return { id: j.id, top: r.top, height: r.height, center: r.top + r.height / 2 };
    });
    pending.current = { id, index, startX: e.clientX, startY: e.clientY, rects: snapshot, moved: false };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: ReactPointerEvent) => {
    const p = pending.current;
    if (!p) return;
    const dy = e.clientY - p.startY;
    if (!p.moved) {
      if (Math.abs(dy) < DRAG_THRESHOLD && Math.abs(e.clientX - p.startX) < DRAG_THRESHOLD) return;
      p.moved = true;
    }
    const from = p.index;
    const unit = p.rects[from].height + GAP;
    const center = p.rects[from].center + dy;
    const ar = activePanelRef.current?.getBoundingClientRect();
    const overActive = activeSortOrder != null && !!ar && center < ar.bottom;
    let to = from;
    if (!overActive) {
      for (let i = from + 1; i < p.rects.length; i++) {
        if (center > p.rects[i].center) to = i; else break;
      }
      for (let i = from - 1; i >= 0; i--) {
        if (center < p.rects[i].center) to = i; else break;
      }
    }
    highlightActive(overActive);
    const next = { id: p.id, from, dy, to, overActive, unit };
    dragRef.current = next;
    setDrag(next);
  };

  const finishClick = (p: NonNullable<typeof pending.current>) => {
    pending.current = null;
    onOpen(p.id);
  };

  const onPointerUp = (e: ReactPointerEvent) => {
    const p = pending.current;
    if (!p) return;
    try { (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId); } catch { /* уже отпущен */ }
    highlightActive(false);
    if (!p.moved) { finishClick(p); return; }
    pending.current = null;
    const d = dragRef.current;
    if (!d) { setDrag(null); return; }

    // никуда не переставили — просто вернуть на место
    if (!d.overActive && d.to === d.from) { dragRef.current = null; setDrag(null); return; }

    const newSort = reorderSortValue(ordered, d.id, d.to, d.overActive, activeSortOrder);

    // «First»: фактические позиции с учётом текущих трансформов драга —
    // именно оттуда карточки поедут, поэтому подскока быть не может
    const first = new Map<string, number>();
    rowEls.current.forEach((el, id) => first.set(id, el.getBoundingClientRect().top));
    flipFrom.current = first;

    // порядок применяем СРАЗУ: пришедший следом по WS тот же sort_order станет
    // no-op вместо перестановки списка посреди анимации
    dragRef.current = null;
    setDrag(null);
    setOverride((o) => ({ ...o, [d.id]: newSort }));
    api.patchJob(d.id, { sort_order: newSort }).catch(onError);
  };

  const onPointerCancel = () => {
    // ОС/жест прерван — откатываем в исходное без перестановки
    pending.current = null;
    dragRef.current = null;
    highlightActive(false);
    setDrag(null);
  };

  const noMotion = reduceMotion();

  // Рендер ОДНОЙ карточки — тело 1:1 как было в инлайн-map ниже (тот же набор
  // пропсов и обработчиков), плюс единственная добавка Task 10 — bundle-чип.
  // Вынесена в функцию, чтобы её могли звать ОБА цикла (обычные карточки и
  // карточки внутри рамки связки) без дублирования кода — рамка ничего не
  // меняет в том, КАК рендерится карточка, только оборачивает подсписок.
  const renderRow = (job: Job, i: number) => {
    const isDragged = drag?.id === job.id;
    let transform = rowTransform(drag, i, isDragged);
    let transition = "";
    if (!noMotion && drag) {
      transition = isDragged ? "none" : `transform ${SHIFT_MS}ms ${EASE}`;
    }
    if (flip) {
      const off = flip.offsets[job.id] ?? 0;
      transform = flip.animating || !off ? "" : `translateY(${off}px)`;
      transition = flip.animating ? `transform ${SHIFT_MS}ms ${EASE}` : "none";
    }
    return (
      <div key={job.id} ref={setRow(job.id)}
           onPointerDown={(e) => onPointerDown(e, job.id, i)}
           onPointerMove={onPointerMove}
           onPointerUp={onPointerUp}
           onPointerCancel={onPointerCancel}
           className={`relative select-none touch-none cursor-grab rounded-lg ${
             isDragged ? "z-20 active:cursor-grabbing shadow-[0_16px_40px_rgba(0,0,0,0.55)]" : "z-0"}`}
           style={{ transform, transition, willChange: drag || flip ? "transform" : undefined }}>
        <JobCard job={job} onError={onError} ownerName={ownerName(job)} net={net} bundle={bundleBadge(job)} />
      </div>
    );
  };

  return (
    // relative — ТОЛЬКО чтобы «призрак» заголовка связки (position: fixed, см.
    // ниже) и линия вставки могли рисоваться поверх списка; на геометрию самих
    // карточек (их position везде остаётся статическим) не влияет
    <div className="flex flex-col gap-3 relative">
      {groups.map((g, gi) => {
        const start = groupStarts[gi];
        if (!g.bundleId) return renderRow(g.jobs[0], start);
        // Блок гармошки (макет 387-394): рамка — НОВАЯ обёртка вокруг
        // подсписка карточек, сами карточки — ровно renderRow, тот же ключ и
        // те же пропсы, что и вне рамки. FLIP/rects мерит каждую карточку по
        // ЕЁ СОБСТВЕННОМУ ref (rowEls, см. setRow/onPointerDown выше) через
        // getBoundingClientRect — эта мера не зависит от глубины вложенности
        // родителя, поэтому вложение сюда не ломает измерения одиночного
        // drag/FLIP. Обводка выбрана НЕ absolutely-positioned overlay:
        // оверлею потребовалась бы либо мёртвая зона под заголовок (её негде
        // взять без изменения gap-3 в НЕтронутом контейнере), либо наложение
        // заголовка на соседнюю карточку — оба хуже, чем безопасная вложенная
        // обёртка, которая не трогает ни одной строки в renderRow/pointer-
        // обработчиках/FLIP-эффектах.
        const n = g.jobs.length;
        const word = pluralRu(n, t("taskForms").split("|") as [string, string, string]);
        const label = `${basename(g.jobs[0].blend_path)} · ${g.jobs[0].scene ?? ""} · ${
          t("bundleFrameCount").replace("{n}", String(n)).replace("{word}", word)}`;
        return (
          <div key={`bundle-${g.bundleId}`} ref={setGroupFrame(g.bundleId)}
               className="border border-accent/35 rounded-2xl bg-accent/[0.03] p-2 flex flex-col gap-1.5">
            <div onPointerDown={(e) => onGroupHeaderPointerDown(e, g.bundleId!, gi, label)}
                 onPointerMove={onGroupHeaderPointerMove}
                 onPointerUp={onGroupHeaderPointerUp}
                 onPointerCancel={onGroupHeaderPointerCancel}
                 title={t("bundleFrameDragHint")}
                 className="flex items-center gap-2.5 px-2.5 py-1 cursor-grab active:cursor-grabbing
                            select-none touch-none">
              <svg width="10" height="14" viewBox="0 0 10 14" fill="none" aria-hidden className="text-dim shrink-0">
                <circle cx="2.5" cy="2.5" r="1.3" fill="currentColor" />
                <circle cx="7.5" cy="2.5" r="1.3" fill="currentColor" />
                <circle cx="2.5" cy="7" r="1.3" fill="currentColor" />
                <circle cx="7.5" cy="7" r="1.3" fill="currentColor" />
                <circle cx="2.5" cy="11.5" r="1.3" fill="currentColor" />
                <circle cx="7.5" cy="11.5" r="1.3" fill="currentColor" />
              </svg>
              <span className="text-[11px] font-bold tracking-wide text-soft bg-accent/10
                                border border-accent/30 px-2.5 py-0.5 rounded-full shrink-0">
                {t("bundleSection")}
              </span>
              <span className="text-xs text-dim truncate">{label}</span>
              <div className="flex-1" />
              <span className="text-xs text-mid shrink-0 hidden sm:inline">{t("bundleFrameHint")}</span>
            </div>
            {g.jobs.map((job, k) => renderRow(job, start + k))}
          </div>
        );
      })}
      {groupDrag && <BundleDragGhost drag={groupDrag} />}
    </div>
  );
}

// Призрак заголовка связки за курсором на время группового drag + подсветка
// места вставки — простое решение по спеке («допустимо ПРОСТОЕ решение...
// БЕЗ анимации карточек»): fixed-позиционирование от точки захвата, без FLIP,
// не читает и не трогает состояние одиночного drag.
function BundleDragGhost({ drag }: { drag: GroupDrag }) {
  // Те же индексы соседей, что и resolveDropBounds на отпускании
  // (dropNeighborIndices — общая арифметика) — призрак физически не может
  // разойтись с коммитом, потому что оба берут их из одной функции.
  const { prevIndex, nextIndex } = dropNeighborIndices(drag.fromIndex, drag.to);
  const prevRow = drag.rows[prevIndex];
  const nextRow = drag.rows[nextIndex];
  const line = prevRow && nextRow ? (prevRow.bottom + nextRow.top) / 2
    : nextRow ? nextRow.top - GAP / 2
      : prevRow ? prevRow.bottom + GAP / 2
        : 0;
  return (
    <>
      <div className="fixed left-0 right-0 h-0.5 bg-accent rounded-full pointer-events-none z-40"
           style={{ top: line, marginInline: 8 }} />
      <div className="fixed flex items-center gap-2 px-3 py-1.5 rounded-xl border border-accent/50
                      bg-panel/90 shadow-[0_16px_40px_rgba(0,0,0,0.55)] pointer-events-none z-40 opacity-85"
           style={{ top: drag.originTop, left: drag.originLeft, width: drag.width,
                    transform: `translateY(${drag.dy}px)` }}>
        <span className="text-[11px] font-bold tracking-wide text-soft bg-accent/10
                          border border-accent/30 px-2.5 py-0.5 rounded-full shrink-0">
          {t("bundleSection")}
        </span>
        <span className="text-xs text-dim truncate">{drag.label}</span>
      </div>
    </>
  );
}

function rowTransform(drag: Drag | null, i: number, isDragged: boolean): string {
  if (!drag) return "";
  if (isDragged) return `translateY(${drag.dy}px) scale(1.03)`;
  let shift = 0;
  if (drag.overActive) {
    if (i > drag.from) shift = -drag.unit;
  } else if (drag.to > drag.from) {
    if (i > drag.from && i <= drag.to) shift = -drag.unit;
  } else if (drag.to < drag.from) {
    if (i >= drag.to && i < drag.from) shift = drag.unit;
  }
  return `translateY(${shift}px)`;
}
