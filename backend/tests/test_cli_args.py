import pytest

from rman.cli_args import ExtraArgsError, parse, parse_and_validate, validate


def test_parse_empty_is_empty_list():
    assert parse(None) == []
    assert parse("") == []
    assert parse("   ") == []


def test_parse_splits_on_whitespace():
    assert parse("--cycles-device OPTIX") == ["--cycles-device", "OPTIX"]


def test_parse_keeps_windows_backslashes():
    # posix-режим shlex съедал бы обратные слэши и ломал пути Windows
    assert parse(r"--addons C:\my\addon") == ["--addons", r"C:\my\addon"]


def test_parse_strips_surrounding_quotes():
    assert parse('--arg "C:\\Program Files\\x"') == ["--arg", r"C:\Program Files\x"]


@pytest.mark.parametrize("flag", ["-o", "-s", "-e", "-S", "-a", "-b"])
def test_validate_rejects_manager_flags(flag):
    with pytest.raises(ExtraArgsError) as ei:
        validate([flag, "value"])
    error_msg = str(ei.value)
    assert flag in error_msg
    assert "занят менеджером" in error_msg


@pytest.mark.parametrize("flag", [
    "-P", "--python", "--python-expr", "--python-text", "--python-console"])
def test_validate_rejects_code_execution_flags(flag):
    with pytest.raises(ExtraArgsError) as ei:
        validate([flag, "value"])
    error_msg = str(ei.value)
    assert flag in error_msg
    assert "исполняет произвольный код" in error_msg


def test_validate_rejects_equals_form():
    # --python-expr=... не должен проскакивать мимо проверки по имени флага
    with pytest.raises(ExtraArgsError):
        validate(["--python-expr=import os"])


def test_validate_allows_ordinary_flags():
    validate(["--cycles-device", "OPTIX", "--threads", "8"])


def test_parse_and_validate_roundtrip():
    assert parse_and_validate("--threads 8") == ["--threads", "8"]
    with pytest.raises(ExtraArgsError):
        parse_and_validate("-o C:/out")


def test_parse_and_validate_rejects_unclosed_double_quote():
    with pytest.raises(ExtraArgsError) as ei:
        parse_and_validate('--arg "unclosed')
    assert "кавычка" in str(ei.value).lower()


def test_parse_and_validate_rejects_unclosed_single_quote():
    with pytest.raises(ExtraArgsError) as ei:
        parse_and_validate("--arg 'x\"")
    assert "кавычка" in str(ei.value).lower()
