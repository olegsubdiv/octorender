"""Разбор и валидация пользовательских аргументов командной строки Blender
(B7). Валидация обязана жить на бэкенде, а не только в UI: PATCH — публичный
эндпоинт, а часть запрещённых флагов исполняет произвольный код."""

import shlex


class ExtraArgsError(ValueError):
    """Аргументы отвергнуты. Текст сообщения показывается пользователю."""


# Флаги, которыми управляет менеджер: их выставляет renderer.build_args,
# дубль от пользователя означал бы конфликт диапазона/вывода/сцены.
MANAGER_FLAGS = ("-o", "-s", "-e", "-S", "-a", "-b")

# Флаги, исполняющие произвольный код. --python-expr вдобавок уже занят
# пре-скриптом (renderer.py), так что он запрещён по обеим причинам.
CODE_FLAGS = ("-P", "--python", "--python-expr", "--python-text",
              "--python-console")


def parse(raw: str | None) -> list[str]:
    """Строка из UI -> список токенов argv.

    posix=False, потому что posix-режим shlex съедает обратные слэши и
    превращает C:\\path в C:path. Кавычки при этом остаются частью токена,
    поэтому снимаем их отдельно."""
    if not raw or not raw.strip():
        return []
    try:
        tokens = shlex.split(raw, posix=False)
    except ValueError as e:
        raise ExtraArgsError("Не удалось разобрать аргументы: непарная кавычка") from e
    out = []
    for tok in tokens:
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            tok = tok[1:-1]
        out.append(tok)
    return out


def _flag_name(token: str) -> str:
    """--python-expr=X -> --python-expr; обычный токен возвращается как есть."""
    return token.split("=", 1)[0]


def validate(args: list[str]) -> None:
    for tok in args:
        if not tok.startswith("-"):
            continue
        name = _flag_name(tok)
        # --python-expr и в MANAGER_FLAGS, и в CODE_FLAGS, но выбираем сообщение про код,
        # так как это основная причина запрета (исполнение произвольного кода опаснее)
        if name in CODE_FLAGS:
            raise ExtraArgsError(
                f"Флаг {name} запрещён, так как исполняет произвольный код")
        if name in MANAGER_FLAGS:
            raise ExtraArgsError(
                f"Флаг {name} занят менеджером и не может быть задан вручную")


def parse_and_validate(raw: str | None) -> list[str]:
    args = parse(raw)
    validate(args)
    return args
