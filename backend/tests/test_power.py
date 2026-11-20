from rman import power


def test_keep_awake_transitions(monkeypatch):
    calls = []
    monkeypatch.setattr(power, "_set_state", lambda flags: calls.append(flags) or 1)
    monkeypatch.setattr(power, "_awake", False)
    power.keep_awake(True)
    power.keep_awake(True)   # повтор в том же состоянии — не дёргает API
    power.keep_awake(False)
    power.keep_awake(False)
    assert calls == [power.ES_CONTINUOUS | power.ES_SYSTEM_REQUIRED,
                     power.ES_CONTINUOUS]


def test_keep_awake_api_failure_does_not_flip_state(monkeypatch):
    # SetThreadExecutionState вернул 0 (сбой) — считаем, что запрет НЕ встал,
    # и следующий вызов пробует снова
    calls = []
    monkeypatch.setattr(power, "_set_state", lambda flags: calls.append(flags) or 0)
    monkeypatch.setattr(power, "_awake", False)
    power.keep_awake(True)
    power.keep_awake(True)
    assert len(calls) == 2


def test_keep_awake_real_api_roundtrip(monkeypatch):
    # smoke по живому kernel32 (как test_win_job): не должно бросать
    monkeypatch.setattr(power, "_awake", False)
    power.keep_awake(True)
    power.keep_awake(False)
