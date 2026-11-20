import { useSyncExternalStore } from "react";

// Единый источник правды «какой поповер удаления сейчас открыт»: открытие
// второго закрывает первый (спека §1), а скраб-превью подавляется, пока
// поповер открыт. Модульный стор, чтобы карточки очереди и hero-карточка
// координировались без проброса контекста через всё дерево.
let openId: string | null = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export const deletePopover = {
  openId: () => openId,
  open(id: string) { if (openId !== id) { openId = id; emit(); } },
  toggle(id: string) { openId = openId === id ? null : id; emit(); },
  close(id?: string) {
    if (id === undefined || openId === id) { openId = null; emit(); }
  },
  subscribe(l: () => void) { listeners.add(l); return () => { listeners.delete(l); }; },
};

/** id открытого поповера (реактивно). */
export function useOpenDeleteId(): string | null {
  return useSyncExternalStore(deletePopover.subscribe, deletePopover.openId,
                              deletePopover.openId);
}
