// Зеркалит чёрный список backend/rman/cli_args.py (MANAGER_FLAGS + CODE_FLAGS).
// Это только раннее предупреждение в UI при правке пресета режима в
// Настройках — источник истины остаётся на бэкенде, который валидирует
// итоговые extra_args при PATCH задачи. Токенизация здесь упрощённая
// (без экранирования кавычек) — для предупреждения этого достаточно.

const MANAGER_FLAGS = ["-o", "-s", "-e", "-S", "-a", "-b"];
const CODE_FLAGS = ["-P", "--python", "--python-expr", "--python-text", "--python-console"];

function tokenize(raw: string): string[] {
  const out: string[] = [];
  const re = /"[^"]*"|'[^']*'|\S+/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(raw)) !== null) {
    let tok = m[0];
    if (tok.length >= 2 && (tok[0] === '"' || tok[0] === "'") && tok[tok.length - 1] === tok[0]) {
      tok = tok.slice(1, -1);
    }
    out.push(tok);
  }
  return out;
}

function flagName(token: string): string {
  // --python-expr=X -> --python-expr; обычный токен возвращается как есть
  const i = token.indexOf("=");
  return i === -1 ? token : token.slice(0, i);
}

/** Первый запрещённый флаг в строке аргументов пресета, либо null. */
export function findBlockedFlag(raw: string): string | null {
  for (const tok of tokenize(raw)) {
    if (!tok.startsWith("-")) continue;
    const name = flagName(tok);
    if (CODE_FLAGS.includes(name) || MANAGER_FLAGS.includes(name)) return name;
  }
  return null;
}
