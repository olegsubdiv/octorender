/**
 * B32: подсказки к типичным варнингам «Только локальный рендер».
 * Тексты варнингов рождаются на бэке (queue_manager._UNFIXABLE_WARNINGS,
 * build_manifest) — матчим по устойчивому префиксу, чтобы переживать
 * хвосты вида «Абсолютный путь: <конкретный путь>».
 */
const HINTS: Array<[prefix: string, key: string]> = [
  ["Композитор пишет файлы", "warnHintFileOutput"],
  ["Основной выход композитора", "warnHintCompositeUnlinked"],
  ["Заданы доп. аргументы", "warnHintExtraArgs"],
  ["Абсолютный путь", "warnHintAbsPath"],
  ["Путь выходит за папку проекта", "warnHintOutsideProject"],
  ["Файл не найден", "warnHintFileMissing"],
  ["Не удалось прочитать", "warnHintFileMissing"],
];

export function warningHintKey(warning: string): string | null {
  return HINTS.find(([prefix]) => warning.startsWith(prefix))?.[1] ?? null;
}
