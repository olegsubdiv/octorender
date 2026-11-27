import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from rman import render_script
from rman.db import Database
from rman.models import JobStatus, FrameStatus
from rman.queue_manager import QueueManager, MAX_RENDER_PASSES, VariantError


class ScriptedRunner:
    """Имитирует RenderProcess: проигрывает заданные события."""
    instances: list = []

    def __init__(self, argv, log_path):
        self.argv = argv
        self.log_path = Path(log_path)
        self.killed = False
        ScriptedRunner.instances.append(self)

    async def run(self, on_event) -> int:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("fake log", encoding="utf-8")
        out_dir = self.log_path.parent.parent / "out"   # <data_dir>/out
        out_dir.mkdir(parents=True, exist_ok=True)
        # диапазон из argv: ... -s S -e E -a
        s = int(self.argv[self.argv.index("-s") + 1])
        e = int(self.argv[self.argv.index("-e") + 1])
        for frame in range(s, e + 1):
            if self.killed:
                return -9
            on_event({"type": "frame", "frame": frame})
            on_event({"type": "progress", "frame": frame, "sample": 32, "total": 64})
            path = out_dir / f"f_{frame:04d}.png"
            path.write_bytes(b"x")
            on_event({"type": "saved", "path": str(path)})
            await asyncio.sleep(0)
        return 0

    def kill(self):
        self.killed = True


class SlowRunner(ScriptedRunner):
    """Как ScriptedRunner, но зависает на первом кадре, пока его не убьют."""
    async def run(self, on_event) -> int:
        on_event({"type": "frame", "frame": 1})
        for _ in range(200):
            if self.killed:
                return -9
            await asyncio.sleep(0.02)
        return 0


@pytest.fixture
def qm(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "C:/fake/blender.exe",
                     runner_factory=ScriptedRunner)
    yield m
    m.stop()


def add(qm, **kw):
    args = dict(blend_path="C:/x/s.blend", scene="Scene", frame_start=1,
                frame_end=3, blender_id=None, output_override=None)
    args.update(kw)
    return qm.db.create_job(**args)


async def run_until_idle(qm, timeout=5.0):
    loop_task = asyncio.create_task(qm.run_loop())
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.02)
        jobs = [qm.job_out(j["id"]) for j in qm.db.list_jobs()]
        if not any(j["status"] in (JobStatus.QUEUED, JobStatus.RENDERING) for j in jobs):
            break
    qm.stop()
    await loop_task


async def test_render_toggle_stays_on_when_queue_empties(qm):
    # тумблер устойчив: очередь опустела (задача DONE), но render_on остаётся
    # True — авто-стоп на пустой очереди убран. render_on проверяем ДО stop()
    # (stop() — это выключение менеджера, оно гасит _running штатно).
    job = add(qm)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    deadline = asyncio.get_event_loop().time() + 5.0
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.02)
        if qm.job_out(job["id"])["status"] == JobStatus.DONE:
            break
    await asyncio.sleep(0.1)  # холостой цикл покрутился — тумблер не должен погаснуть
    assert qm.job_out(job["id"])["status"] == JobStatus.DONE
    assert qm.render_on is True  # тумблер не гаснет на пустой очереди
    qm.stop()
    await loop_task


async def test_keep_awake_on_during_job_off_when_idle(qm):
    transitions = []

    def fake_awake(on):
        # пишем только переходы: холостой цикл зовёт False каждые 50 мс
        if not transitions or transitions[-1] != on:
            transitions.append(on)

    qm.keep_awake = fake_awake
    add(qm)
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert transitions == [True, False]


async def test_keep_awake_untouched_when_queue_empty(qm):
    transitions = []

    def fake_awake(on):
        if not transitions or transitions[-1] != on:
            transitions.append(on)

    qm.keep_awake = fake_awake
    qm.set_render_on(True)  # очередь пуста — запрет сна не должен вставать
    await run_until_idle(qm)
    assert True not in transitions


async def test_render_off_returns_job_to_queued(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "x", runner_factory=SlowRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    m.set_render_on(True)
    loop = asyncio.create_task(m.run_loop())
    for _ in range(100):
        await asyncio.sleep(0.02)
        if m._active_job_id == job["id"]:
            break
    m.set_render_on(False)   # локальный стоп
    await asyncio.sleep(0.1)
    m.stop()
    await loop
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED.value


async def test_render_off_final_emit_clears_current_frame(tmp_path):
    # залипание hero-панели: финальный job_update после локального стопа обязан
    # прийти уже с current_frame/local_phase == None — фронт держит задачу в
    # «Сейчас рендерится», пока видит current_frame != null, и QUEUED-статус
    # его не спасает (current_frame приоритетнее в выборе активной карточки)
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "x", runner_factory=SlowRunner)
    updates: list = []
    m.bus.subscribe(
        lambda e: updates.append(e) if e["type"] == "job_update" else None)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    m.set_render_on(True)
    loop = asyncio.create_task(m.run_loop())
    for _ in range(100):
        await asyncio.sleep(0.02)
        if m._current_frame is not None:  # кадр пошёл — есть чему залипать
            break
    m.set_render_on(False)   # локальный стоп
    await asyncio.sleep(0.1)
    m.stop()
    await loop
    ours = [e["job"] for e in updates if e["job"]["id"] == job["id"]]
    assert ours, "не было ни одного job_update"
    last = ours[-1]
    assert last["status"] == JobStatus.QUEUED.value
    assert last["current_frame"] is None
    assert last["local_phase"] is None


async def test_job_renders_to_done(qm):
    job = add(qm)
    qm.set_render_on(True)
    await run_until_idle(qm)
    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.DONE
    assert out["frames_done"] == 3
    assert (Path(qm.data_dir) / "logs" / f"{job['id']}.log").exists()


def test_effective_output_prefers_resolved_over_raw(qm):
    row = {"output_resolved": "C:/resolved/", "output_override": "//never/{scene}/"}
    assert qm.effective_output(row) == "C:/resolved/"


def test_effective_output_falls_back_to_raw_without_resolved(qm):
    row = {"output_resolved": None, "output_override": "//out/"}
    assert qm.effective_output(row) == "//out/"


def test_effective_output_none_when_both_empty(qm):
    assert qm.effective_output({"output_resolved": None, "output_override": None}) is None


def test_job_out_output_path_uses_resolved_template_over_raw(qm):
    # B6 потребитель: job_out строит отображаемый output_path так же, как и
    # _run_job — раскрытым путём, а не сырым шаблоном с литеральными токенами
    job = add(qm, output_override="//never/{scene}/")
    qm.db.update_job(job["id"], output_resolved="C:/resolved/")
    out = qm.job_out(job["id"])
    assert out["output_path"] == "C:/resolved/"


async def test_run_job_passes_preview_pre_script_for_exr(qm):
    # проводка: единственная строка, реально включающая фичу превью
    # (`pre_script=pre_script` в build_args внутри _run_job) — снятие этого
    # аргумента полностью выключает превью, но строковые тесты
    # build_pre_script (test_render_script.py) этого не ловят, т.к. вызывают
    # генератор напрямую, а не через реальный проход _run_job. Этот тест
    # целится в argv РЕАЛЬНО запущенного раннера.
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], file_format="OPEN_EXR")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert job["id"] in expr
    assert "render_write" in expr


async def test_run_job_skips_preview_pre_script_for_png(qm):
    # Ревью Finding 1: для НЕ-EXR форматов вывода превью-блок Blender'у не
    # передаётся — PIL и так читает PNG/JPEG/TIFF/TGA/BMP напрямую, а
    # повторное наложение view transform поверх уже display-referred файла
    # испортило бы картинку (плоский повторный тон-мэппинг).
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], file_format="PNG")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert job["id"] not in expr
    assert "_rman_preview_write" not in expr  # маркеры кадра (render_write) есть всегда


async def test_run_job_passes_extra_args_to_argv(qm):
    # проводка: единственная строка, реально включающая фичу. Строковые тесты
    # build_args этого не ловят — они зовут генератор напрямую
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], extra_args="--threads 8")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    assert "--threads" in argv
    assert argv[argv.index("--threads") + 1] == "8"
    # и стоят перед -a
    assert argv.index("--threads") < argv.index("-a")


async def test_run_job_uses_output_resolved_in_argv_over_raw_template(qm):
    # B6 потребитель: сборка argv в _run_job (-o) должна брать РАСКРЫТЫЙ путь
    # (output_resolved), а не сырой output_override с токенами — иначе Blender
    # получил бы буквальный "{scene}" в пути вывода
    job = add(qm, frame_start=1, frame_end=1,
             output_override="//never/{scene}/frame_####")
    qm.db.update_job(job["id"], output_resolved="C:/resolved/frame_####")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    assert argv[argv.index("-o") + 1] == "C:/resolved/frame_####"
    assert not any("{scene}" in a for a in argv)


async def test_run_job_ignores_broken_extra_args(qm):
    # в БД могла осесть строка, не проходящая валидацию (правка файла руками,
    # откат версии). Рендер обязан пойти БЕЗ аргументов, а не упасть
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], extra_args="-o C:/hijack")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    assert "C:/hijack" not in argv


async def test_run_job_puts_variant_view_layer_name_in_python_expr(qm):
    # проводка Task 3: вариантный пре-скрипт (variant_script.build_variant_pre)
    # реально попадает в argv реального прохода, а не только строится в
    # изоляции (это ловят тесты test_variant_script.py)
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], view_layer="ViewLayer 2")
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert repr("ViewLayer 2") in expr
    assert "RMAN_VARIANT_MISS view_layer=" in expr


async def test_run_job_without_variant_fields_keeps_argv_unchanged(qm):
    # регрессия (как в этапе A): задача без view_layer/camera/collections_json
    # не получает вариантный префикс вовсе — argv совпадает бит-в-бит с тем,
    # что было до Task 3 (build_pre_script() без вариантной части)
    job = add(qm, frame_start=1, frame_end=1)
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert expr == render_script.build_pre_script(skip_existing=True)


async def test_render_emits_frame_repl_events_for_replication(qm):
    # важный фикс #3: живая репликация кадров рендера, не только снапшот —
    # NetworkService слушает bus и вещает эти события удалённым узлам
    qm.node_id = "aaa"
    seen: list = []
    qm.bus.subscribe(lambda e: seen.append(e) if e["type"] == "frame_repl" else None)
    job = add(qm, frame_start=1, frame_end=1)
    qm.set_render_on(True)
    await run_until_idle(qm)

    kinds = [e["fields"]["status"] for e in seen]
    assert kinds == [FrameStatus.RENDERING, FrameStatus.DONE]
    assert all(e["job_id"] == job["id"] and e["frame"] == 1 for e in seen)
    rendering_evt, done_evt = seen
    assert "started_at" in rendering_evt["fields"]
    assert Path(done_evt["fields"]["output_file"]).name == "f_0001.png"
    assert "finished_at" in done_evt["fields"]
    assert done_evt["fields"]["node_id"] == "aaa"  # только 'saved' несёт node_id
    assert "node_id" not in rendering_evt["fields"]


async def test_networked_job_claims_frames_and_emits_claim_repl(qm):
    # своя задача, но в сети виден живой пир: наш прогресс по кадрам должен
    # клеймиться в реплику, иначе пир не знает, что этот кадр уже кто-то
    # рендерит, и может его задублировать. (owner_id foreign недостижим для
    # реально рендерящейся здесь задачи — _next_job берёт только свои/ничьи
    # задачи; foreign-owner ветка _job_is_networked покрыта юнит-тестом ниже)
    from rman.net.claims import ClaimsRuntime
    qm.node_id = "aaa"
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus)
    qm.db.upsert_peer("bbb", "B", "1.2.3.4", 8720, time.time(), "{}")
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    claim_events = []
    qm.bus.subscribe(lambda e: claim_events.append(e)
                     if e["type"] == "claim_repl" else None)

    qm.set_render_on(True)
    await run_until_idle(qm)

    rows = qm.db.claims(job["id"])
    assert {r["frame"] for r in rows} == {1, 2}
    assert all(r["node_id"] == "aaa" for r in rows)
    assert {e["frame"] for e in claim_events} == {1, 2}
    assert all(e["job_id"] == job["id"] and e["node_id"] == "aaa"
              for e in claim_events)


async def test_non_networked_job_does_not_claim_frames(qm):
    # своя задача, ни одного пира в сети — клеймы не нужны никому
    from rman.net.claims import ClaimsRuntime
    qm.node_id = "aaa"
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus)
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    claim_events = []
    qm.bus.subscribe(lambda e: claim_events.append(e)
                     if e["type"] == "claim_repl" else None)

    qm.set_render_on(True)
    await run_until_idle(qm)

    assert qm.db.claims(job["id"]) == []
    assert claim_events == []


def test_job_is_networked_foreign_owner(qm):
    qm.node_id = "aaa"
    job = add(qm)
    qm.db.update_job(job["id"], _from_network=True, owner_id="bbb")
    assert qm._job_is_networked(job["id"]) is True


def test_job_is_networked_own_job_no_peers(qm):
    qm.node_id = "aaa"
    job = add(qm)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    assert qm._job_is_networked(job["id"]) is False


def test_job_is_networked_own_job_with_live_peer(qm):
    qm.node_id = "aaa"
    job = add(qm)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm.db.upsert_peer("bbb", "B", "1.2.3.4", 8720, time.time(), "{}")
    assert qm._job_is_networked(job["id"]) is True


def test_job_is_networked_own_job_with_stale_peer(qm):
    qm.node_id = "aaa"
    job = add(qm)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    qm.db.upsert_peer("bbb", "B", "1.2.3.4", 8720, time.time() - 999, "{}")
    assert qm._job_is_networked(job["id"]) is False


def test_job_is_networked_uses_claims_ttl_not_hardcoded_60(qm):
    # окно свежести пира должно следовать за claims.ttl_s, а не жить своей
    # жизнью — иначе поменять claim_ttl_s в настройках не поменяет фактическое
    # поведение планировщика
    from rman.net.claims import ClaimsRuntime
    qm.node_id = "aaa"
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus, ttl_s=5)
    job = add(qm)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    # пир свежий по умолчанию (окно 60с), но протухший при ttl_s=5
    qm.db.upsert_peer("bbb", "B", "1.2.3.4", 8720, time.time() - 10, "{}")
    assert qm._job_is_networked(job["id"]) is False


async def test_queue_paused_does_not_start(qm):
    add(qm)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.1)
    qm.stop()
    await loop_task
    assert ScriptedRunner.instances == []


async def test_sort_order_determines_run_order(qm):
    first = add(qm, blend_path="C:/x/first.blend")
    second = add(qm, blend_path="C:/x/second.blend")
    qm.edit_job(second["id"], {"sort_order": -1})  # second перетащили в начало очереди
    qm.set_render_on(True)
    await run_until_idle(qm)
    assert len(ScriptedRunner.instances) == 2
    # первым должен был запуститься job, перемещённый в начало очереди
    assert "C:/x/second.blend" in ScriptedRunner.instances[0].argv
    assert qm.job_out(second["id"])["status"] == JobStatus.DONE
    assert qm.job_out(first["id"])["status"] == JobStatus.DONE


SC_CLEAN = {"name": "Scene", "frame_start": 1, "frame_end": 3, "camera": None,
            "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
            "file_outputs": [], "composite_linked": True}
SC_FILEOUT = {"name": "Comp", "frame_start": 1, "frame_end": 3, "camera": None,
              "engine": "BLENDER_EEVEE_NEXT", "output_path": "//out/",
              "file_format": "OPEN_EXR",
              "file_outputs": ["//passes/"], "composite_linked": True}
SC_UNLINKED = {"name": "Raw", "frame_start": 1, "frame_end": 3, "camera": None,
               "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
               "file_outputs": [], "composite_linked": False}


def _set_scenes(qm, job_id, *scs, warnings=None):
    qm.db.update_job(job_id, scenes_json=json.dumps(list(scs), ensure_ascii=False),
                     warnings_json=(json.dumps(warnings, ensure_ascii=False)
                                    if warnings else None))


def test_edit_scene_recomputes_warnings_and_refreshes_format(qm):
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, SC_FILEOUT)
    qm.edit_job(job["id"], {"scene": "Comp"})
    j = qm.db.get_job(job["id"])
    assert j["file_format"] == "OPEN_EXR"
    assert j["engine"] == "BLENDER_EEVEE_NEXT"
    assert QueueManager._FILE_OUTPUT_WARNING in json.loads(j["warnings_json"])
    # обратно на чистую сцену: варнинг снимается, формат возвращается
    qm.edit_job(job["id"], {"scene": "Scene"})
    j = qm.db.get_job(job["id"])
    assert j["warnings_json"] is None
    assert j["file_format"] == "PNG"


def test_edit_scene_unlinked_composite_adds_warning(qm):
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, SC_UNLINKED)
    qm.edit_job(job["id"], {"scene": "Raw"})
    j = qm.db.get_job(job["id"])
    assert QueueManager._COMPOSITE_UNLINKED_WARNING in json.loads(j["warnings_json"])


def test_edit_scene_keeps_file_level_warnings(qm):
    job = add(qm)
    file_warn = "Файл не найден: //tex/missing.png"
    _set_scenes(qm, job["id"], SC_CLEAN, SC_FILEOUT, warnings=[file_warn])
    qm.edit_job(job["id"], {"scene": "Comp"})
    got = json.loads(qm.db.get_job(job["id"])["warnings_json"])
    assert got == [file_warn, QueueManager._FILE_OUTPUT_WARNING]
    # откат сцены: файловый варнинг остаётся, сценовый уходит
    qm.edit_job(job["id"], {"scene": "Scene"})
    got = json.loads(qm.db.get_job(job["id"])["warnings_json"])
    assert got == [file_warn]


def test_extra_args_adds_local_only_warning(qm):
    job = add(qm)
    qm.edit_job(job["id"], {"extra_args": "--threads 8"})
    j = qm.db.get_job(job["id"])
    assert QueueManager._EXTRA_ARGS_WARNING in json.loads(j["warnings_json"])


def test_clearing_extra_args_removes_warning_and_keeps_manifest(qm):
    job = add(qm)
    qm.db.update_job(job["id"], manifest_json=json.dumps([["a.blend", 1, 1]]))
    qm.edit_job(job["id"], {"extra_args": "--threads 8"})
    assert qm.db.get_job(job["id"])["warnings_json"] is not None
    qm.edit_job(job["id"], {"extra_args": ""})
    j = qm.db.get_job(job["id"])
    assert j["warnings_json"] is None
    # ключевое отличие от пути File Output: манифест НЕ сбрасывается, значит
    # очистка аргументов возвращает задачу в сеть без повторного анализа
    assert j["manifest_json"] is not None


def test_scene_change_keeps_extra_args_warning(qm):
    # мутационная проверка: если _scene_warnings_json снимает
    # _UNFIXABLE_WARNINGS вместо _SCENE_WARNINGS, варнинг аргументов
    # исчезнет при смене сцены и задача молча уедет в сеть
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, SC_FILEOUT)
    qm.edit_job(job["id"], {"extra_args": "--threads 8"})
    qm.edit_job(job["id"], {"scene": "Comp"})
    got = json.loads(qm.db.get_job(job["id"])["warnings_json"])
    assert QueueManager._EXTRA_ARGS_WARNING in got
    assert QueueManager._FILE_OUTPUT_WARNING in got
    # и обратно на чистую сцену: сценовый уходит, аргументный остаётся
    qm.edit_job(job["id"], {"scene": "Scene"})
    got = json.loads(qm.db.get_job(job["id"])["warnings_json"])
    assert got == [QueueManager._EXTRA_ARGS_WARNING]


# --- B6: раскрытие токенов пути вывода в edit_job ---

def test_edit_output_override_with_tokens_sets_output_resolved(qm):
    job = add(qm)  # scene по умолчанию "Scene" (см. add())
    qm.edit_job(job["id"], {"output_override": "//render/{scene}/"})
    j = qm.db.get_job(job["id"])
    assert j["output_resolved"] == "//render/Scene/"


def test_edit_output_override_without_tokens_leaves_output_resolved_null(qm):
    job = add(qm)
    qm.edit_job(job["id"], {"output_override": "//render/flat/"})
    j = qm.db.get_job(job["id"])
    assert j["output_resolved"] is None


def test_edit_scene_change_recomputes_output_resolved_for_existing_template(qm):
    # спека: пересчёт при смене scene, если output_override уже содержит
    # {scene} — иначе раскрытый путь молча отстал бы от новой сцены
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, SC_FILEOUT)
    qm.edit_job(job["id"], {"output_override": "//render/{scene}/"})
    assert qm.db.get_job(job["id"])["output_resolved"] == "//render/Scene/"
    qm.edit_job(job["id"], {"scene": "Comp"})
    assert qm.db.get_job(job["id"])["output_resolved"] == "//render/Comp/"


def test_edit_unrelated_field_does_not_touch_output_resolved(qm):
    job = add(qm)
    qm.edit_job(job["id"], {"output_override": "//render/{scene}/"})
    before = qm.db.get_job(job["id"])["output_resolved"]
    qm.edit_job(job["id"], {"extra_args": "--threads 8"})
    assert qm.db.get_job(job["id"])["output_resolved"] == before


def test_edit_clearing_output_override_resets_output_resolved_to_null(qm):
    job = add(qm)
    qm.edit_job(job["id"], {"output_override": "//render/{scene}/"})
    assert qm.db.get_job(job["id"])["output_resolved"] is not None
    qm.edit_job(job["id"], {"output_override": None})
    assert qm.db.get_job(job["id"])["output_resolved"] is None


def test_foreign_job_with_warning_is_not_picked(qm):
    # проводка гейта: варнинг реально запрещает воркеру взять чужую задачу.
    # По умолчанию qm.online() == False, а этот гейт в _next_job проверяется
    # РАНЬШЕ warnings_json и уже сам по себе отсеет любую чужую задачу — тест
    # должен различать именно варнинг, поэтому online принудительно включаем
    qm.online = lambda: True
    job = add(qm)
    qm.db.update_job(job["id"], owner_id="other-node",
                     status=JobStatus.QUEUED.value,
                     manifest_json=json.dumps([["a.blend", 1, 1]]),
                     warnings_json=json.dumps([QueueManager._EXTRA_ARGS_WARNING]))
    assert qm._next_job() is None


def test_edit_scene_unknown_scene_leaves_warnings_untouched(qm):
    # сцены нет в scenes_json (легаси/рассинхрон) — ничего не пересчитываем
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, warnings=["Абсолютный путь: C:/tex.png"])
    qm.edit_job(job["id"], {"scene": "Nope"})
    j = qm.db.get_job(job["id"])
    assert json.loads(j["warnings_json"]) == ["Абсолютный путь: C:/tex.png"]
    assert j["file_format"] is None  # add() создаёт задачу без file_format — не трогали


def test_edit_frame_range_does_not_touch_warnings(qm):
    job = add(qm)
    _set_scenes(qm, job["id"], SC_CLEAN, SC_FILEOUT, warnings=["Файл не найден: x"])
    qm.edit_job(job["id"], {"frame_end": 5})
    j = qm.db.get_job(job["id"])
    assert json.loads(j["warnings_json"]) == ["Файл не найден: x"]


# --- B5: create_variants (клонирование задач-вариантов) ---

SCV_A = {"name": "SceneA", "frame_start": 1, "frame_end": 5, "camera": "CamA",
        "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
        "file_outputs": [], "composite_linked": True,
        "view_layers": [{"name": "L1", "use": True}, {"name": "L2", "use": False}],
        "cameras": ["CamA", "CamB"], "collections": [{"name": "Props", "render": True}]}
SCV_B = {"name": "SceneB", "frame_start": 10, "frame_end": 12, "camera": "CamA",
        "engine": "BLENDER_EEVEE_NEXT", "output_path": "//out2/",
        "file_format": "OPEN_EXR", "file_outputs": ["//passes/"],
        "composite_linked": True, "view_layers": [{"name": "L1", "use": True}],
        "cameras": ["CamA"], "collections": []}
SCV_LEGACY = {"name": "SceneOld", "frame_start": 1, "frame_end": 3, "camera": None,
             "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
             "file_outputs": [], "composite_linked": True}  # легаси: без view_layers/cameras/collections


def _variant_job(qm, **kw):
    job = add(qm, scene="SceneA", **kw)
    _set_scenes(qm, job["id"], SCV_A, SCV_B)
    return qm.db.get_job(job["id"])


def test_create_variants_404_unknown_job(qm):
    with pytest.raises(VariantError) as exc:
        qm.create_variants("nope", [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert exc.value.status == 404


def test_create_variants_403_foreign_owner(qm):
    job = _variant_job(qm)
    qm.db.update_job(job["id"], owner_id="other-node")
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert exc.value.status == 403
    assert "владелец" in str(exc.value)


def test_create_variants_409_analyzing(qm):
    job = _variant_job(qm)
    qm.db.update_job(job["id"], status=JobStatus.ANALYZING.value)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert exc.value.status == 409
    assert "анализ" in str(exc.value)


def test_create_variants_400_empty_selections(qm):
    job = _variant_job(qm)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [])
    assert exc.value.status == 400
    assert "пуст" in str(exc.value)


def test_create_variants_400_unknown_scene(qm):
    job = _variant_job(qm)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "Nope", "view_layer": "L1", "camera": "CamA"}])
    assert exc.value.status == 400
    assert "Nope" in str(exc.value)


def test_create_variants_400_unknown_view_layer(qm):
    job = _variant_job(qm)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "SceneA", "view_layer": "Nope", "camera": "CamA"}])
    assert exc.value.status == 400
    assert "Nope" in str(exc.value)


def test_create_variants_400_unknown_camera(qm):
    job = _variant_job(qm)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "Nope"}])
    assert exc.value.status == 400
    assert "Nope" in str(exc.value)


def test_create_variants_409_legacy_scene_without_view_layers(qm):
    # легаси-анализ: у сцены нет ключа view_layers (сделан до probe v2) —
    # 409 вместо попытки сверить слой/камеру с данными, которых нет
    job = add(qm, scene="SceneOld")
    _set_scenes(qm, job["id"], SCV_LEGACY)
    with pytest.raises(VariantError) as exc:
        qm.create_variants(job["id"], [{"scene": "SceneOld", "view_layer": "L1", "camera": "CamA"}])
    assert exc.value.status == 409
    assert "анализ" in str(exc.value)


def test_create_variants_creates_clone_and_assigns_bundle_id(qm):
    job = _variant_job(qm)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneB", "view_layer": "L1", "camera": "CamA"}])
    assert result["skipped"] == 0
    assert len(result["created"]) == 1
    clone = result["created"][0]
    assert clone["scene"] == "SceneB"
    assert clone["view_layer"] == "L1"
    assert clone["camera"] == "CamA"
    original = qm.db.get_job(job["id"])
    assert original["bundle_id"]
    assert qm.db.get_job(clone["id"])["bundle_id"] == original["bundle_id"]


def test_create_variants_clone_frames_match_selected_scene_range(qm):
    job = _variant_job(qm)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneB", "view_layer": "L1", "camera": "CamA"}])
    clone_id = result["created"][0]["id"]
    frames = qm.db.frames(clone_id)
    assert sorted(f["frame"] for f in frames) == [10, 11, 12]  # SCV_B: 10..12
    clone = qm.db.get_job(clone_id)
    assert (clone["frame_start"], clone["frame_end"]) == (10, 12)
    assert clone["blend_path"] == job["blend_path"]


def test_create_variants_clone_owner_is_this_node_and_queued(qm):
    qm.node_id = "me"
    job = _variant_job(qm)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert clone["owner_id"] == "me"
    assert clone["status"] == JobStatus.QUEUED.value
    assert clone["enabled"] == 1


def test_create_variants_diff_skips_selection_matching_original(qm):
    # исходная сама — "живой участник связки"; выставляем её вариантные
    # поля так, чтобы селекция буквально совпала
    job = _variant_job(qm)
    qm.db.update_job(job["id"], view_layer="L1", camera="CamA")
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert result["created"] == []
    assert result["skipped"] == 1


def test_create_variants_diff_skips_existing_bundle_member_on_repeat_call(qm):
    job = _variant_job(qm)
    sel = [{"scene": "SceneB", "view_layer": "L1", "camera": "CamA"}]
    first = qm.create_variants(job["id"], sel)
    assert len(first["created"]) == 1
    second = qm.create_variants(job["id"], sel)
    assert second["created"] == []
    assert second["skipped"] == 1


def test_create_variants_inherits_manifest_and_packed_path_verbatim(qm):
    job = _variant_job(qm)
    manifest = json.dumps([{"relpath": "s.blend", "sha256": "abc", "size": 1}])
    qm.db.update_job(job["id"], manifest_json=manifest,
                     packed_blend_path="C:/packed/x.blend")
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert clone["manifest_json"] == manifest
    assert clone["packed_blend_path"] == "C:/packed/x.blend"


def test_create_variants_clone_without_manifest_stays_without_manifest(qm):
    # спека: если у исходной warnings_json НЕ пуст и манифеста нет — клон
    # наследует это как есть, БЕЗ повторного анализа
    job = _variant_job(qm)
    qm.db.update_job(job["id"], manifest_json=None,
                     warnings_json=json.dumps(["Файл не найден: x"]))
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert clone["manifest_json"] is None


def test_create_variants_file_output_warning_for_variant_scene(qm):
    job = _variant_job(qm)  # SceneB несёт file_outputs
    result = qm.create_variants(
        job["id"], [{"scene": "SceneB", "view_layer": "L1", "camera": "CamA"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert QueueManager._FILE_OUTPUT_WARNING in json.loads(clone["warnings_json"])


def test_create_variants_extra_args_warning_inherited(qm):
    job = _variant_job(qm)
    qm.db.update_job(job["id"], extra_args="--threads 8")
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert QueueManager._EXTRA_ARGS_WARNING in json.loads(clone["warnings_json"])
    assert clone["extra_args"] == "--threads 8"


def test_create_variants_output_resolved_uses_clone_view_layer(qm):
    job = _variant_job(qm)
    qm.db.update_job(job["id"], output_override="//render/{view_layer}_{camera}/")
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clone = qm.db.get_job(result["created"][0]["id"])
    assert clone["output_resolved"] == "//render/L2_CamB/"


def test_create_variants_collections_written_to_clone_not_original(qm):
    job = _variant_job(qm)
    collections = [{"name": "Props", "render": False}]
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}], collections)
    clone = qm.db.get_job(result["created"][0]["id"])
    assert json.loads(clone["collections_json"]) == collections
    original = qm.db.get_job(job["id"])
    assert original["collections_json"] is None


def test_create_variants_sort_order_between_original_and_next_foreign_job(qm):
    job = _variant_job(qm)
    foreign = add(qm, blend_path="C:/x/other.blend")
    qm.edit_job(foreign["id"], {"sort_order": job["sort_order"] + 10})
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"},
                    {"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    clones = [qm.db.get_job(c["id"]) for c in result["created"]]
    orig_sort = qm.db.get_job(job["id"])["sort_order"]
    foreign_sort = qm.db.get_job(foreign["id"])["sort_order"]
    sorts = sorted(c["sort_order"] for c in clones)
    assert orig_sort < sorts[0] < sorts[1] < foreign_sort


def test_create_variants_sort_order_increments_without_next_job(qm):
    job = _variant_job(qm)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"},
                    {"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}])
    sorts = sorted(qm.db.get_job(c["id"])["sort_order"] for c in result["created"])
    orig_sort = qm.db.get_job(job["id"])["sort_order"]
    assert orig_sort < sorts[0] < sorts[1]


def test_create_variants_emits_job_update_for_original_and_clones(qm):
    job = _variant_job(qm)
    events = []
    qm.bus.subscribe(lambda e: events.append(e) if e["type"] == "job_update" else None)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    ids = {e["job"]["id"] for e in events}
    assert job["id"] in ids
    assert result["created"][0]["id"] in ids


def test_create_variants_duplicate_selections_in_one_request_create_one_clone(qm):
    # Minor 1 (ревью раунд 2): дубль ВНУТРИ одного запроса — не только между
    # вызовами — тоже не должен плодить две одинаковые задачи
    job = _variant_job(qm)
    sel = {"scene": "SceneA", "view_layer": "L2", "camera": "CamB"}
    result = qm.create_variants(job["id"], [sel, dict(sel)])
    assert len(result["created"]) == 1
    assert result["skipped"] == 1


@pytest.mark.parametrize("status", [
    JobStatus.RENDERING.value, JobStatus.ERROR.value, JobStatus.DONE.value])
def test_create_variants_allowed_for_rendering_error_done_original(qm, status):
    # Minor 2 (ревью раунд 2): гейт по статусу — ТОЛЬКО ANALYZING (спека:
    # клон не трогает кадры/прогресс исходной, значит RENDERING ей клонов не
    # мешает). Защита от будущего необоснованного расширения гейта.
    job = _variant_job(qm)
    qm.db.update_job(job["id"], status=status)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert len(result["created"]) == 1


def test_create_variants_clone_row_enabled_zero_until_final_update(qm, monkeypatch):
    # Important (ревью раунд 2): гонка полусозданного клона. db.create_job
    # вставляет строку QUEUED + enabled=1(дефолт) + owner_id=NULL; между этим
    # INSERT и финальным update_job (который дозаполняет view_layer/camera/
    # scenes_json/bundle_id/...) run_loop (тик 0.05с в отдельном потоке —
    # Database._lock берётся на КАЖДЫЙ вызов отдельно, не на всю операцию)
    # может схватить строку как обычную свою QUEUED-задачу без единого гейта
    # по манифесту/варнингам (_next_job, ветка "свои") и отрендерить её БЕЗ
    # слоя/камеры. Фикс: create_job(enabled=0), enabled=1 — только в
    # финальном update_job, одной атомарной записью с остальными полями.
    #
    # Мутационная проверка: если убрать kwarg enabled=0 из вызова db.create_job
    # внутри create_variants, spy_create_job упадёт на assert ниже — тест
    # реально ловит откат фикса, а не просто проверяет конечное enabled==1.
    job = _variant_job(qm)
    seen = {}
    real_create_job = qm.db.create_job
    real_update_job = qm.db.update_job

    def spy_create_job(*a, **kw):
        assert kw.get("enabled") == 0, (
            "клон обязан рождаться enabled=0 — иначе окно гонки открыто")
        row = real_create_job(*a, **kw)
        seen["id"] = row["id"]
        return row

    def spy_update_job(job_id, **fields):
        if job_id == seen.get("id") and not seen.get("checked"):
            # именно ПЕРЕД первым update_job по клону строка обязана быть
            # ещё enabled=0 — это и есть закрытое по построению окно гонки
            assert qm.db.get_job(job_id)["enabled"] == 0
            seen["checked"] = True
        return real_update_job(job_id, **fields)

    monkeypatch.setattr(qm.db, "create_job", spy_create_job)
    monkeypatch.setattr(qm.db, "update_job", spy_update_job)
    result = qm.create_variants(
        job["id"], [{"scene": "SceneA", "view_layer": "L1", "camera": "CamA"}])
    assert seen.get("checked"), "update_job по клону не перехвачен — тест ничего не проверил"
    clone = qm.db.get_job(result["created"][0]["id"])
    assert clone["enabled"] == 1  # к моменту ответа клон снова планируем


async def test_cancel_mid_render(qm, tmp_path):
    qm.runner_factory = SlowRunner
    job = add(qm)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.2)
    qm.cancel_job(job["id"])
    await asyncio.sleep(0.2)
    qm.stop()
    await loop_task
    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.CANCELED
    # кадр вернулся в PENDING, а не завис в RENDERING
    assert all(f["status"] != FrameStatus.RENDERING for f in qm.db.frames(job["id"]))


def test_retry_error_job_to_queued(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], status=JobStatus.ERROR.value, error="boom")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=ScriptedRunner)
    m.retry_job(job["id"])
    row = db.get_job(job["id"])
    assert row["status"] == JobStatus.QUEUED.value and row["error"] is None


def test_retry_canceled_job_to_queued(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], status=JobStatus.CANCELED.value)
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=ScriptedRunner)
    m.retry_job(job["id"])
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED.value


async def test_stop_mid_render_leaves_job_queued(qm):
    qm.runner_factory = SlowRunner
    job = add(qm)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.2)
    qm.stop()
    await loop_task
    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.QUEUED
    assert all(f["status"] != FrameStatus.RENDERING for f in qm.db.frames(job["id"]))


async def test_stuck_frame_reset_emits_frame_repl(qm):
    # finally-блок _run_job пишет сброс зависшего RENDERING-кадра напрямую
    # в БД — без frame_repl-события реплики не узнают о сбросе и останутся
    # со старым RENDERING навсегда (мирроринг остальных frame-записей в on_event)
    qm.runner_factory = SlowRunner
    job = add(qm)
    seen = []
    qm.bus.subscribe(lambda e: seen.append(e) if e["type"] == "frame_repl" else None)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.2)
    qm.stop()
    await loop_task
    resets = [e for e in seen if e["fields"].get("status") == FrameStatus.PENDING]
    assert any(e["job_id"] == job["id"] and e["frame"] == 1 for e in resets)


async def test_resume_continues_from_first_pending(qm):
    job = add(qm, frame_end=5)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE)
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE)
    qm.set_render_on(True)
    await run_until_idle(qm)
    runner = ScriptedRunner.instances[0]
    assert runner.argv[runner.argv.index("-s") + 1] == "3"
    assert qm.job_out(job["id"])["status"] == JobStatus.DONE


def test_recovery_marks_rendering_as_queued(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], status=JobStatus.RENDERING.value)
    QueueManager(db, data_dir=tmp_path,
                 resolve_blender=lambda bid: "x", runner_factory=ScriptedRunner)
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED


def test_recovery_resets_rendering_frames(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], status=JobStatus.RENDERING.value)
    db.update_frame(job["id"], 2, status=FrameStatus.RENDERING.value)
    QueueManager(db, data_dir=tmp_path,
                 resolve_blender=lambda bid: "x", runner_factory=ScriptedRunner)
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED
    frames = db.frames(job["id"])
    assert all(f["status"] != FrameStatus.RENDERING for f in frames)
    assert next(f for f in frames if f["frame"] == 2)["status"] == FrameStatus.PENDING


def test_recovery_interrupted_render_to_queued(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    db.update_job(job["id"], status=JobStatus.RENDERING.value)
    db.update_frame(job["id"], 1, status=FrameStatus.RENDERING.value)
    # новый менеджер прогоняет recovery в __init__
    QueueManager(db, data_dir=tmp_path,
                 resolve_blender=lambda bid: "x", runner_factory=ScriptedRunner)
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED.value
    assert db.frames(job["id"])[0]["status"] == FrameStatus.PENDING.value


async def test_cancelled_run_loop_cleans_up(qm):
    qm.runner_factory = SlowRunner
    job = add(qm)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.2)
    loop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop_task
    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.QUEUED
    assert all(f["status"] != FrameStatus.RENDERING for f in qm.db.frames(job["id"]))


async def test_run_loop_survives_resolve_error(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []

    def boom(_bid):
        raise RuntimeError("no blender")

    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=boom, runner_factory=ScriptedRunner)
    add(m, blend_path="C:/x/a.blend")
    add(m, blend_path="C:/x/b.blend")
    m.set_render_on(True)
    loop_task = asyncio.create_task(m.run_loop())
    deadline = asyncio.get_event_loop().time() + 5
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.02)
        jobs = [m.job_out(j["id"]) for j in m.db.list_jobs()]
        if all(j["status"] not in (JobStatus.QUEUED, JobStatus.RENDERING) for j in jobs):
            break
    m.stop()
    await loop_task
    jobs = [m.job_out(j["id"]) for j in m.db.list_jobs()]
    assert len(jobs) == 2
    assert all(j["status"] == JobStatus.ERROR for j in jobs)
    assert all("no blender" in (j["error"] or "") for j in jobs)


async def test_error_exit_marks_job_error(qm):
    class FailRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "error", "message": "simulated failure"})
            return 1
    qm.runner_factory = FailRunner
    job = add(qm)
    qm.set_render_on(True)
    await run_until_idle(qm)
    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.ERROR
    assert "simulated failure" in out["error"]


class _BlockingRunner:
    """Раннер, «рендерящий» до kill(); kill безопасен из чужого потока."""
    def __init__(self, argv, log_path):
        self.killed = False
        self._evt = asyncio.Event()
        self._loop = None

    async def run(self, on_event):
        self._loop = asyncio.get_running_loop()
        await self._evt.wait()
        return -1

    def kill(self):
        self.killed = True
        if self._loop:
            self._loop.call_soon_threadsafe(self._evt.set)


async def test_stop_from_other_thread_kills_active_render(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    from rman.db import Database
    from rman.models import JobStatus
    from rman.queue_manager import QueueManager

    db = Database(tmp_path / "t.sqlite3")
    runners = []

    def factory(argv, log_path):
        r = _BlockingRunner(argv, log_path)
        runners.append(r)
        return r

    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "blender",
                      runner_factory=factory)
    job = db.create_job("C:/x.blend", "Scene", 1, 2)
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    while not runners:
        await asyncio.sleep(0.01)

    t = threading.Thread(target=qm.stop)
    t.start()
    t.join(timeout=5)
    await asyncio.wait_for(loop_task, timeout=5)

    assert runners[0].killed
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED.value


class _ScriptedRunner:
    """Отдаёт заданные события, затем ждёт kill; имитирует сохранение кадра.

    `go` — необязательный asyncio.Event; если задан, раннер ждёт его перед
    тем как начать отдавать события (нужно тестам, которым важно, чтобы
    события пришли строго после некоторого внешнего действия — иначе порядок
    гонки между корутиной раннера и остальным тестовым кодом недетерминирован).
    """
    def __init__(self, argv, log_path, events, go=None):
        self.killed = False
        self._events = events
        self._evt = asyncio.Event()
        self._loop = None
        self._go = go

    async def run(self, on_event):
        self._loop = asyncio.get_running_loop()
        if self._go is not None:
            await self._go.wait()
        for e in self._events:
            on_event(e)
            await asyncio.sleep(0)
        await self._evt.wait()
        return -1

    def kill(self):
        self.killed = True
        if self._loop:
            self._loop.call_soon_threadsafe(self._evt.set)


async def test_render_off_stops_active_render(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    from rman.db import Database
    from rman.queue_manager import QueueManager
    db = Database(tmp_path / "q.sqlite3")
    runners = []

    def factory(argv, log_path):
        r = _ScriptedRunner(argv, log_path, [])
        runners.append(r)
        return r

    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                      runner_factory=factory)
    job = db.create_job("C:/x.blend", "S", 1, 5)
    qm.set_render_on(True)
    task = asyncio.create_task(qm.run_loop())
    while not runners:
        await asyncio.sleep(0.01)

    qm.set_render_on(False)
    for _ in range(200):
        if db.get_job(job["id"])["status"] == "QUEUED":
            break
        await asyncio.sleep(0.02)
    assert runners[0].killed
    assert db.get_job(job["id"])["status"] == "QUEUED"
    qm.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_preemption_after_saved_frame(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    from rman.db import Database
    from rman.queue_manager import QueueManager
    db = Database(tmp_path / "p.sqlite3")
    runners = []
    # первый раннер должен отдать свои события (frame+saved) только после
    # того, как тест переставит b выше a — иначе _maybe_preempt увидит ещё
    # старый sort_order и вытеснения не случится (гонка с этим тестом же).
    go = asyncio.Event()

    def factory(argv, log_path):
        # первый раннер: рендерит кадр 1 и «сохраняет» его, затем ждёт
        if runners:
            r = _ScriptedRunner(argv, log_path, [])
        else:
            events = [
                {"type": "frame", "frame": 1},
                {"type": "saved", "path": "C:/r/0001.png"},
            ]
            r = _ScriptedRunner(argv, log_path, events, go=go)
        runners.append(r)
        return r

    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                      runner_factory=factory)
    a = db.create_job("C:/a.blend", "S", 1, 5)
    b = db.create_job("C:/b.blend", "S", 1, 5)
    qm.set_render_on(True)
    task = asyncio.create_task(qm.run_loop())
    while not runners:
        await asyncio.sleep(0.01)
    # поднимаем b выше a — после сохранённого кадра a должна вытесниться
    qm.edit_job(b["id"], {"sort_order": db.get_job(a["id"])["sort_order"] - 1})
    go.set()
    for _ in range(200):
        if len(runners) == 2:
            break
        await asyncio.sleep(0.02)
    assert len(runners) == 2, "вторая задача не стартовала после вытеснения"
    ja = db.get_job(a["id"])
    assert ja["status"] in ("QUEUED", "RENDERING")  # вернулась в очередь
    done = [f for f in db.frames(a["id"]) if f["status"] == "DONE"]
    assert [f["frame"] for f in done] == [1]  # готовый кадр не потерян
    qm.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_crash_exit_code_message_human_readable(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    from rman.db import Database
    from rman.queue_manager import QueueManager

    class CrashRunner:
        def __init__(self, argv, log_path): pass
        async def run(self, on_event): return 11
        def kill(self): pass

    db = Database(tmp_path / "c.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                      runner_factory=CrashRunner)
    job = db.create_job("C:/x.blend", "S", 1, 2)
    qm.set_render_on(True)
    task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        if db.get_job(job["id"])["status"] == "ERROR":
            break
        await asyncio.sleep(0.02)
    err = db.get_job(job["id"])["error"]
    assert "аварийно (код 11)" in err
    assert "включении рендера" in err
    qm.stop()
    await asyncio.wait_for(task, timeout=5)


PROBE_DATA = {
    "file_version": "4.4.0",
    "active_scene": "Shot",
    "scenes": [
        {"name": "Scene", "frame_start": 1, "frame_end": 10, "camera": None,
         "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG"},
        {"name": "Shot", "frame_start": 5, "frame_end": 8, "camera": "Cam",
         "engine": "CYCLES", "output_path": "C:/r/shot_####", "file_format": "PNG"},
    ],
}


def _make_qm(tmp_path, probe, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    from rman.db import Database
    from rman.queue_manager import QueueManager
    db = Database(tmp_path / "a.sqlite3")
    return QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "blender",
                        probe=probe, suggest_blender=lambda v: "b44"), db


def _wait_status(db, job_id, statuses, timeout=5.0):
    import time as _t
    deadline = _t.monotonic() + timeout
    while _t.monotonic() < deadline:
        job = db.get_job(job_id)
        if job and job["status"] in statuses:
            return job
        _t.sleep(0.02)
    raise AssertionError(f"status not reached: {statuses}, now {db.get_job(job_id)}")


def test_add_job_analyzes_in_background(tmp_path, monkeypatch):
    qm, db = _make_qm(tmp_path, lambda p: PROBE_DATA, monkeypatch)
    job = qm.add_job("C:/x.blend")
    assert job["status"] == "ANALYZING"
    done = _wait_status(db, job["id"], {"QUEUED"})
    assert done["scene"] == "Shot"           # активная сцена файла
    assert (done["frame_start"], done["frame_end"]) == (5, 8)
    assert done["blender_id"] == "b44"
    assert done["engine"] == "CYCLES"
    assert done["file_format"] == "PNG"
    frames = db.frames(job["id"])
    assert [f["frame"] for f in frames] == [5, 6, 7, 8]


def test_add_job_video_format_rejected_at_analysis(tmp_path, monkeypatch):
    data = {**PROBE_DATA,
            "scenes": [{**PROBE_DATA["scenes"][1], "file_format": "FFMPEG"}]}
    qm, db = _make_qm(tmp_path, lambda p: data, monkeypatch)
    job = qm.add_job("C:/x.blend")
    err = _wait_status(db, job["id"], {"ERROR"})
    assert "Видео-формат" in err["error"]


def test_add_job_malformed_scene_data_sets_error_not_stuck_analyzing(tmp_path, monkeypatch):
    bad_data = {"file_version": "4.4.0", "scenes": [{"name": "S"}]}  # нет file_format и др.
    qm, db = _make_qm(tmp_path, lambda p: bad_data, monkeypatch)
    job = qm.add_job("C:/x.blend")
    err = _wait_status(db, job["id"], {"ERROR"})  # не должна зависнуть в ANALYZING
    assert err["status"] == JobStatus.ERROR.value


def test_add_job_probe_error_preserves_details(tmp_path, monkeypatch):
    from rman import blend_probe

    def boom(path):
        raise blend_probe.ProbeError(
            "Не удалось проанализировать файл", details="...blender stdout tail...")

    qm, db = _make_qm(tmp_path, boom, monkeypatch)
    job = qm.add_job("C:/x.blend")
    err = _wait_status(db, job["id"], {"ERROR"})
    assert "Не удалось проанализировать файл" in err["error"]
    assert "blender stdout tail" in err["error"]


class SkippingRunner(ScriptedRunner):
    """Blender с выключенной перезаписью: часть кадров пропускает (их файлы уже
    РЕАЛЬНО есть на диске — пишем непустой файл, как настоящий skip-existing)."""
    skip_frames: set = set()

    async def run(self, on_event) -> int:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        out_dir = self.log_path.parent.parent / "skipout"
        out_dir.mkdir(parents=True, exist_ok=True)
        s = int(self.argv[self.argv.index("-s") + 1])
        e = int(self.argv[self.argv.index("-e") + 1])
        for frame in range(s, e + 1):
            if self.killed:
                return -9
            if frame in SkippingRunner.skip_frames:
                p = out_dir / f"f_{frame:04d}.png"
                p.write_bytes(b"existing-frame")  # реальный уже существующий кадр
                on_event({"type": "skipped", "path": str(p), "frame": frame})
            else:
                on_event({"type": "frame", "frame": frame})
                p = out_dir / f"f_{frame:04d}.png"
                p.write_bytes(b"x")
                on_event({"type": "saved", "path": str(p)})
            await asyncio.sleep(0)
        return 0


async def _wait_job(db, job_id, statuses, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        job = db.get_job(job_id)
        if job and job["status"] in statuses:
            return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"не дождались {statuses}: {db.get_job(job_id)}")


async def test_all_frames_skipped_reports_note(tmp_path):
    db = Database(tmp_path / "sk1.sqlite3")
    ScriptedRunner.instances = []
    SkippingRunner.skip_frames = {1, 2, 3}
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=SkippingRunner)
    job = db.create_job("C:/x.blend", "S", 1, 3)
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.DONE.value})
    assert "все кадры (3)" in j["error"]
    assert "уже были" in j["error"]
    assert all(f["status"] == FrameStatus.DONE.value for f in db.frames(job["id"]))
    assert m.render_on is True  # тумблер не гаснет на пустой очереди
    m.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_partial_skip_reports_counts(tmp_path):
    db = Database(tmp_path / "sk2.sqlite3")
    ScriptedRunner.instances = []
    SkippingRunner.skip_frames = {1, 3}
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=SkippingRunner)
    job = db.create_job("C:/x.blend", "S", 1, 3)
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.DONE.value})
    assert "Отрендерено кадров: 1" in j["error"]
    assert "пропущено уже существующих: 2" in j["error"]
    m.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_done_without_skips_has_no_note(tmp_path):
    db = Database(tmp_path / "sk3.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=ScriptedRunner)
    job = db.create_job("C:/x.blend", "S", 1, 2)
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.DONE.value})
    assert j["error"] is None
    m.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_preflight_unavailable_output_dir(tmp_path):
    db = Database(tmp_path / "pf.sqlite3")
    ScriptedRunner.instances = []
    blocker = tmp_path / "blocker"
    blocker.write_text("файл вместо папки", encoding="utf-8")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=ScriptedRunner)
    job = db.create_job("C:/x.blend", "S", 1, 2,
                        output_override=str(blocker / "sub" / "f_####"))
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.ERROR.value})
    assert "Папка вывода недоступна" in j["error"]
    assert ScriptedRunner.instances == []  # Blender даже не запускался
    m.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_preflight_checks_resolved_output_dir_not_raw_template(tmp_path):
    # B6 потребитель: _preflight_output_dir должен проверять папку
    # ЭФФЕКТИВНОГО (раскрытого) пути, а не сырой шаблон с токенами — иначе
    # реально недоступная папка вывода не была бы поймана до запуска Blender
    db = Database(tmp_path / "pf2.sqlite3")
    ScriptedRunner.instances = []
    blocker = tmp_path / "blocker"
    blocker.write_text("файл вместо папки", encoding="utf-8")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=ScriptedRunner)
    job = db.create_job("C:/x.blend", "S", 1, 2,
                        output_override="//never/{scene}/f_####")
    db.update_job(job["id"], output_resolved=str(blocker / "sub" / "f_####"))
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.ERROR.value})
    assert "Папка вывода недоступна" in j["error"]
    assert ScriptedRunner.instances == []  # Blender даже не запускался
    m.stop()
    await asyncio.wait_for(task, timeout=5)


def test_output_dir_for_variants(tmp_path):
    from rman.queue_manager import output_dir_for
    blend = str(tmp_path / "proj" / "x.blend")
    assert output_dir_for(blend, "//render/") == tmp_path / "proj" / "render"
    assert output_dir_for(blend, "//render/shot_####") == tmp_path / "proj" / "render"
    assert output_dir_for(blend, "C:/out/") == Path("C:/out")
    assert output_dir_for(blend, "C:/out/shot_####") == Path("C:/out")
    assert output_dir_for(blend, None) is None


async def test_repeated_fra_lines_keep_first_started_at(tmp_path):
    """Blender печатает Fra:N в каждой строке лога — started_at кадра
    не должен перезаписываться повторными событиями того же кадра."""
    db = Database(tmp_path / "fra.sqlite3")
    ScriptedRunner.instances = []

    class RepeatingRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            out_dir = self.log_path.parent.parent / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            on_event({"type": "frame", "frame": 1})
            await asyncio.sleep(0.15)
            on_event({"type": "frame", "frame": 1})  # повтор той же Fra-строки
            path = out_dir / "f_0001.png"
            path.write_bytes(b"x")
            on_event({"type": "saved", "path": str(path)})
            return 0

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=RepeatingRunner)
    job = db.create_job("C:/x.blend", "S", 1, 1)
    m.set_render_on(True)
    task = asyncio.create_task(m.run_loop())
    j = await _wait_job(db, job["id"], {JobStatus.DONE.value})
    frame = db.frames(job["id"])[0]
    assert frame["finished_at"] - frame["started_at"] >= 0.1, \
        "started_at перезаписан повторным событием кадра"
    m.stop()
    await asyncio.wait_for(task, timeout=5)


async def test_stale_placeholder_removed_without_network(tmp_path):
    """Critical: 0-байтовый огрызок от убитого рендера не должен вечно
    пропускать кадр. networked=False (пиров нет) — раньше снятие
    плейсхолдеров работало только в сети."""
    # имя каталога намеренно НЕ "out" — ScriptedRunner (после Step 0) сам
    # пишет реальные файлы в <data_dir>/out, и совпадение имён затёрло бы
    # оба тестовых файла его собственной записью
    out = tmp_path / "custom_out"
    out.mkdir()
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "x",
                     runner_factory=ScriptedRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 2,
                        output_override=str(out / "f_####"))
    stale = out / "f_0001.png"
    stale.write_bytes(b"")            # огрызок от убитого прошлого прохода
    real = out / "f_0002.png"
    real.write_bytes(b"realdata")     # настоящий готовый кадр — не трогать
    m.set_render_on(True)
    await run_until_idle(m)
    assert not stale.exists(), "0-байтовый плейсхолдер дыры должен сниматься"
    assert real.read_bytes() == b"realdata", "реальный кадр трогать нельзя"


async def test_stale_placeholder_removed_uses_resolved_token_path(tmp_path):
    # B6 потребитель: плейсхолдеры/_ph_path (skip-existing) должны лечь по
    # РАСКРЫТОМУ пути, а не по сырому шаблону с токенами — иначе буквальный
    # "{scene}" в пути означал бы, что плейсхолдер и реальный кадр Blender
    # никогда не совпадут, и skip-existing перестал бы работать
    out = tmp_path / "custom_out"
    out.mkdir()
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     runner_factory=ScriptedRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 2,
                        output_override="//never/{scene}/f_####")
    db.update_job(job["id"], output_resolved=str(out / "f_####"))
    stale = out / "f_0001.png"
    stale.write_bytes(b"")            # огрызок от убитого прошлого прохода
    real = out / "f_0002.png"
    real.write_bytes(b"realdata")     # настоящий готовый кадр — не трогать
    m.set_render_on(True)
    await run_until_idle(m)
    assert not stale.exists(), "0-байтовый плейсхолдер дыры должен сниматься"
    assert real.read_bytes() == b"realdata", "реальный кадр трогать нельзя"


def test_build_manifest_relative_and_warnings(tmp_path):
    from rman.queue_manager import build_manifest
    blend = tmp_path / "proj" / "shot.blend"
    blend.parent.mkdir(parents=True)
    blend.write_bytes(b"BLEND")
    tex = tmp_path / "proj" / "tex" / "wood.png"
    tex.parent.mkdir()
    tex.write_bytes(b"PNG")
    hashes = {}

    def fake_ingest(p):
        hashes[str(p)] = f"hash-{p.name}"
        return f"hash-{p.name}"

    manifest, warnings = build_manifest(
        str(blend), ["//tex/wood.png", "C:/abs/path.png", "//missing.png"],
        fake_ingest)
    assert manifest[0]["relpath"] == "shot.blend"
    assert manifest[1] == {"relpath": "tex/wood.png",
                           "sha256": "hash-wood.png", "size": 3}
    assert any("Абсолютный путь" in w for w in warnings)
    assert any("Файл не найден" in w for w in warnings)


def test_build_manifest_rejects_path_traversal_outside_project(tmp_path):
    from rman.queue_manager import build_manifest
    blend = tmp_path / "proj" / "shot.blend"
    blend.parent.mkdir(parents=True)
    blend.write_bytes(b"BLEND")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"PNG")

    def fake_ingest(p):
        raise AssertionError("traversal dep must not be ingested")

    manifest, warnings = build_manifest(str(blend), ["//../outside.png"], fake_ingest)
    assert any("Путь выходит за папку проекта" in w for w in warnings)
    assert all(m["relpath"] != "../outside.png" for m in manifest)
    assert not any("outside.png" in m["relpath"] for m in manifest)


def test_build_manifest_dedups_repeated_dep(tmp_path):
    from rman.queue_manager import build_manifest
    blend = tmp_path / "proj" / "shot.blend"
    blend.parent.mkdir(parents=True)
    blend.write_bytes(b"BLEND")
    tex = tmp_path / "proj" / "tex" / "wood.png"
    tex.parent.mkdir()
    tex.write_bytes(b"PNG")
    calls = []

    def fake_ingest(p):
        calls.append(str(p))
        return f"hash-{p.name}"

    manifest, warnings = build_manifest(
        str(blend), ["//tex/wood.png", "//tex/wood.png"], fake_ingest)
    dep_entries = [m for m in manifest if m["relpath"] == "tex/wood.png"]
    assert len(dep_entries) == 1
    assert calls.count(str(tex.resolve())) == 1


def test_analyze_stores_manifest_or_warnings(tmp_path, monkeypatch):
    # чистый файл -> manifest_json заполнен, warnings NULL;
    # файл с абсолютным путём -> manifest NULL, warnings заполнены
    blend = tmp_path / "clean.blend"
    blend.write_bytes(b"BLEND")
    clean_data = {**PROBE_DATA, "deps": []}
    qm, db = _make_qm(tmp_path, lambda p: clean_data, monkeypatch)
    job = qm.add_job(str(blend))
    done = _wait_status(db, job["id"], {"QUEUED"})
    assert done["manifest_json"] is not None
    assert done["warnings_json"] is None
    manifest = json.loads(done["manifest_json"])
    assert manifest[0]["relpath"] == blend.name

    blend2 = tmp_path / "abs.blend"
    blend2.write_bytes(b"BLEND")
    abs_data = {**PROBE_DATA, "deps": ["C:/abs.png"]}
    qm2, db2 = _make_qm(tmp_path, lambda p: abs_data, monkeypatch)
    job2 = qm2.add_job(str(blend2))
    done2 = _wait_status(db2, job2["id"], {"QUEUED"})
    # спека 2026-09-21: путевой варнинг больше не зануляет манифест —
    # сохраняется частичный (blend), сеть закрывает сам warnings_json
    assert done2["manifest_json"] is not None
    assert not QueueManager.network_allowed(done2)
    assert done2["warnings_json"] is not None
    warnings = json.loads(done2["warnings_json"])
    assert any("Абсолютный путь" in w for w in warnings)


def test_reanalysis_preserves_extra_args_warning(tmp_path, monkeypatch):
    # C1 (whole-branch ревью): _analyze_job_slotted писал warnings_json
    # ЦЕЛИКОМ из результатов probe+autopack — варнинга доп. аргументов там
    # взяться неоткуда, build_manifest про extra_args ничего не знает. Задача
    # в ERROR без scenes_json с заданными extra_args (поля в ERROR
    # редактируемы) после «Повторить» (retry_job -> пере-анализ) уезжала в
    # сеть с валидным манифестом и БЕЗ варнинга — чужой узел рендерил без
    # аргументов молча неверные кадры.
    blend = tmp_path / "clean.blend"
    blend.write_bytes(b"BLEND")
    clean_data = {**PROBE_DATA, "deps": []}
    qm, db = _make_qm(tmp_path, lambda p: clean_data, monkeypatch)
    job = db.create_job_analyzing(str(blend))
    db.update_job(job["id"], extra_args="--threads 8")
    job = db.get_job(job["id"])

    qm._analyze_job_slotted(job["id"], job)

    done = db.get_job(job["id"])
    assert done["status"] == JobStatus.QUEUED.value
    warnings = json.loads(done["warnings_json"])
    assert QueueManager._EXTRA_ARGS_WARNING in warnings
    # единственный варнинг — аргументный: манифест должен сохраниться, иначе
    # ломается симметрия с edit_job («очистка аргументов возвращает задачу в
    # сеть без повторного анализа» подразумевает, что сам факт варнинга
    # аргументов не блокирует манифест)
    assert done["manifest_json"] is not None


# --- B6: раскрытие токенов пути вывода в финале _analyze_job_slotted ---

def test_analyze_sets_output_resolved_when_template_has_tokens(tmp_path, monkeypatch):
    blend = tmp_path / "clean.blend"
    blend.write_bytes(b"BLEND")
    clean_data = {**PROBE_DATA, "deps": []}
    qm, db = _make_qm(tmp_path, lambda p: clean_data, monkeypatch)
    job = db.create_job_analyzing(str(blend))
    db.update_job(job["id"], output_override="//render/{scene}_{engine}/")
    job = db.get_job(job["id"])

    qm._analyze_job_slotted(job["id"], job)

    done = db.get_job(job["id"])
    assert done["status"] == JobStatus.QUEUED.value
    # активная сцена PROBE_DATA — "Shot", engine "CYCLES" -> нижним регистром
    assert done["output_resolved"] == "//render/Shot_cycles/"


def test_analyze_output_resolved_null_without_tokens(tmp_path, monkeypatch):
    blend = tmp_path / "clean.blend"
    blend.write_bytes(b"BLEND")
    clean_data = {**PROBE_DATA, "deps": []}
    qm, db = _make_qm(tmp_path, lambda p: clean_data, monkeypatch)
    job = db.create_job_analyzing(str(blend))
    db.update_job(job["id"], output_override="//render/flat/")
    job = db.get_job(job["id"])

    qm._analyze_job_slotted(job["id"], job)

    assert db.get_job(job["id"])["output_resolved"] is None


def test_analyze_uses_fresh_row_for_output_resolved(tmp_path, monkeypatch):
    # как и с _EXTRA_ARGS_WARNING (C1): переданный в функцию job-параметр
    # может отстать от БД (например, output_override выставили ПОСЛЕ фетча,
    # что и происходит в _analyze_job — слот освобождается не сразу).
    # output_resolved обязан считаться от СВЕЖЕЙ строки, а не от устаревшего
    # параметра — иначе шаблон с токенами уехал бы в сеть нераскрытым.
    blend = tmp_path / "clean.blend"
    blend.write_bytes(b"BLEND")
    clean_data = {**PROBE_DATA, "deps": []}
    qm, db = _make_qm(tmp_path, lambda p: clean_data, monkeypatch)
    stale_job = db.create_job_analyzing(str(blend))  # ещё без output_override
    db.update_job(stale_job["id"], output_override="//render/{scene}/")

    qm._analyze_job_slotted(stale_job["id"], stale_job)  # передан УСТАРЕВШИЙ job

    assert db.get_job(stale_job["id"])["output_resolved"] == "//render/Shot/"


def test_render_on_does_not_resume_interrupted_jobs(tmp_path, monkeypatch):
    """Тумблер «рендер» больше не возобновляет прерванные задачи (спека
    изменена в Task 4): ERROR/CANCELED остаются как есть — их поднимает
    пользователь (через enabled-тумблер задачи) или recovery при старте."""
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "rs.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "bl",
                     runner_factory=ScriptedRunner,
                     probe=lambda p: PROBE_DATA, suggest_blender=lambda v: None)
    err = db.create_job("C:/b.blend", "S", 1, 2)
    db.update_job(err["id"], status=JobStatus.ERROR.value, error="упал")
    canc = db.create_job("C:/c.blend", "S", 1, 2)
    db.update_job(canc["id"], status=JobStatus.CANCELED.value)
    done = db.create_job("C:/d.blend", "S", 1, 2)
    db.update_job(done["id"], status=JobStatus.DONE.value)
    never = db.create_job_analyzing("C:/e.blend")
    db.update_job(never["id"], status=JobStatus.ERROR.value, error="анализ не удался")

    m.set_render_on(True)

    assert db.get_job(err["id"])["status"] == JobStatus.ERROR.value
    assert db.get_job(canc["id"])["status"] == JobStatus.CANCELED.value
    assert db.get_job(done["id"])["status"] == JobStatus.DONE.value
    assert db.get_job(never["id"])["status"] == JobStatus.ERROR.value
    m.stop()


# --- Task 4: планировщик — чужие задачи и гейты ---

def _make_foreign_job(qm, owner="bbb", warnings=None, manifest=True, status=None,
                      frame_start=1, frame_end=3):
    job = add(qm, frame_start=frame_start, frame_end=frame_end)
    fields = {
        "owner_id": owner,
        "manifest_json": (json.dumps([{"relpath": "s.blend", "sha256": "h", "size": 1}])
                          if manifest else None),
        "warnings_json": json.dumps(warnings) if warnings else None,
    }
    if status is not None:
        fields["status"] = status
    qm.db.update_job(job["id"], _from_network=True, **fields)
    return qm.db.get_job(job["id"])


def test_next_job_skips_foreign_queued_when_online_false(qm):
    qm.node_id = "aaa"
    qm.online = lambda: False
    _make_foreign_job(qm)
    assert qm._next_job() is None


def test_next_job_takes_foreign_queued_when_online_true(qm):
    qm.node_id = "aaa"
    qm.online = lambda: True
    job = _make_foreign_job(qm)
    nxt = qm._next_job()
    assert nxt is not None and nxt["id"] == job["id"]


def test_next_job_skips_foreign_job_with_warnings(qm):
    qm.node_id = "aaa"
    qm.online = lambda: True
    _make_foreign_job(qm, warnings=["не удалось прочитать файл"])
    assert qm._next_job() is None


def test_next_job_skips_foreign_job_without_manifest(qm):
    qm.node_id = "aaa"
    qm.online = lambda: True
    _make_foreign_job(qm, manifest=False)
    assert qm._next_job() is None


def test_next_job_skips_foreign_job_when_blender_unavailable(qm):
    qm.node_id = "aaa"
    qm.online = lambda: True
    qm.blender_available = lambda v: False
    _make_foreign_job(qm)
    assert qm._next_job() is None


def test_next_job_takes_foreign_rendering_job_with_free_frames(qm):
    # несколько воркеров одной задачи: RENDERING-чужая со свободными кадрами
    # тоже кандидат
    qm.node_id = "aaa"
    qm.online = lambda: True
    job = _make_foreign_job(qm, status=JobStatus.RENDERING.value)
    nxt = qm._next_job()
    assert nxt is not None and nxt["id"] == job["id"]


def test_next_job_skips_foreign_rendering_job_when_all_frames_claimed(qm):
    from rman.net.claims import ClaimsRuntime
    qm.node_id = "aaa"
    qm.online = lambda: True
    job = _make_foreign_job(qm, status=JobStatus.RENDERING.value,
                            frame_start=1, frame_end=2)
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus)
    now = time.time()
    qm.db.upsert_peer("ccc", "C", "1.2.3.4", 8720, now, "{}")
    qm.db.upsert_claim(job["id"], 1, "ccc", now)
    qm.db.upsert_claim(job["id"], 2, "ccc", now)
    assert qm._next_job() is None


def test_next_job_respects_skip_until(qm):
    qm.node_id = "aaa"
    qm.online = lambda: True
    job = _make_foreign_job(qm)
    qm._skip_until[job["id"]] = time.time() + 100
    assert qm._next_job() is None
    qm._skip_until[job["id"]] = time.time() - 1
    nxt = qm._next_job()
    assert nxt is not None and nxt["id"] == job["id"]


def test_next_job_orders_own_and_foreign_by_sort_order(qm):
    # единый порядок по sort_order — чужая задача с меньшим sort_order
    # выбирается раньше своей, «свои» не имеют встроенного приоритета
    qm.node_id = "aaa"
    qm.online = lambda: True
    own = add(qm, blend_path="C:/own.blend")
    foreign = _make_foreign_job(qm, frame_start=1, frame_end=1)
    own_sort_order = qm.db.get_job(own["id"])["sort_order"]
    qm.db.update_job(foreign["id"], sort_order=own_sort_order - 1)
    nxt = qm._next_job()
    assert nxt is not None and nxt["id"] == foreign["id"]


def test_owner_completion_check_all_done_with_files_marks_job_done(qm, tmp_path):
    qm.node_id = "aaa"
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa",
                     status=JobStatus.RENDERING.value)
    f1 = tmp_path / "f1.png"
    f1.write_bytes(b"x")
    f2 = tmp_path / "f2.png"
    f2.write_bytes(b"x")
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value, output_file=str(f1))
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE.value, output_file=str(f2))

    qm.owner_completion_check(job["id"])

    assert qm.db.get_job(job["id"])["status"] == JobStatus.DONE.value


def test_owner_completion_check_missing_local_file_resets_and_requeues(qm, tmp_path):
    # свой (локально отрендеренный) DONE-кадр без файла на диске — реальная
    # потеря: откат в PENDING и задача обратно в QUEUED, чтобы владелец
    # перерендерил (иначе _next_job пропустил бы её как свою RENDERING)
    qm.node_id = "aaa"
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa",
                     status=JobStatus.RENDERING.value)
    f1 = tmp_path / "f1.png"
    f1.write_bytes(b"x")
    missing = tmp_path / "missing.png"  # не создан на диске
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value, output_file=str(f1))
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE.value, output_file=str(missing))
    events = []
    qm.bus.subscribe(lambda e: events.append(e) if e["type"] == "frame_repl" else None)

    qm.owner_completion_check(job["id"])

    out = qm.db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value  # не закрыта, отдана на перерендер
    frame2 = next(f for f in qm.db.frames(job["id"]) if f["frame"] == 2)
    assert frame2["status"] == FrameStatus.PENDING.value
    assert frame2["delivered"] == 0          # сброшен, а не «доставлен»
    assert frame2["output_file"] is None
    assert frame2["node_id"] is None
    assert any(e["frame"] == 2 and e["fields"]["status"] == FrameStatus.PENDING.value
              for e in events)


def test_owner_completion_check_resets_all_missing_local_frames(qm, tmp_path):
    # ДВЕ дыры без файла — сбрасываются ОБЕ (не только первая: раньше был
    # early-return после первой)
    qm.node_id = "aaa"
    job = add(qm, frame_start=1, frame_end=3)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa",
                     status=JobStatus.RENDERING.value)
    ok = tmp_path / "ok.png"
    ok.write_bytes(b"x")
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value, output_file=str(ok))
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "gone2.png"))
    qm.db.update_frame(job["id"], 3, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "gone3.png"))

    qm.owner_completion_check(job["id"])

    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    assert frames[2]["status"] == FrameStatus.PENDING.value
    assert frames[3]["status"] == FrameStatus.PENDING.value
    assert frames[1]["status"] == FrameStatus.DONE.value


def test_owner_completion_check_waits_for_undelivered_remote_frame(qm, tmp_path):
    # DONE-кадр, отрендеренный УДАЛЁННЫМ воркером, чей файл ещё не долетел
    # (node_id чужой): не сбрасываем и НЕ закрываем — ждём доставки
    qm.node_id = "aaa"
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa",
                     status=JobStatus.RENDERING.value)
    f1 = tmp_path / "f1.png"
    f1.write_bytes(b"x")
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value, output_file=str(f1))
    # кадр 2 — от воркера bbb, файла на этом узле ещё нет
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "intransit.png"), node_id="bbb")

    qm.owner_completion_check(job["id"])

    out = qm.db.get_job(job["id"])
    assert out["status"] == JobStatus.RENDERING.value  # ждём, не закрыта
    frame2 = next(f for f in qm.db.frames(job["id"]) if f["frame"] == 2)
    assert frame2["status"] == FrameStatus.DONE.value  # чужой кадр не сброшен


async def test_undelivered_frame_reset_after_grace(qm, tmp_path):
    """Воркер жив, но кадр не приехал — после grace откатываем в PENDING,
    иначе задача висит в RENDERING вечно."""
    qm.node_id = "me"
    qm.peers_provider = lambda: [{"node_id": "w1", "last_seen": time.time()}]
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], owner_id="me", status=JobStatus.RENDERING.value)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value,
                       node_id="w1", output_file=str(tmp_path / "never.png"))
    qm._delivery_grace_s = 0.05
    qm._maintain_own_render(job["id"])          # первое наблюдение — не трогаем
    assert qm.db.frames(job["id"])[0]["status"] == FrameStatus.DONE.value
    time.sleep(0.06)
    qm._maintain_own_render(job["id"])          # grace истёк
    assert qm.db.frames(job["id"])[0]["status"] == FrameStatus.PENDING.value


def test_owner_completion_check_concurrent_missing_local_no_silent_done(qm, tmp_path):
    # регресс на гонку двухфазной проверки: несколько потоков одновременно
    # зовут owner_completion_check на задаче со своей дырой без файла. Без
    # сериализации один поток мог закрыть задачу DONE, пока другой откатил
    # кадр в PENDING → тихая потеря. Инвариант: задача НИКОГДА не DONE, если
    # есть PENDING-кадр.
    import threading
    qm.node_id = "aaa"
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa",
                     status=JobStatus.RENDERING.value)
    ok = tmp_path / "ok.png"
    ok.write_bytes(b"x")
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value, output_file=str(ok))
    qm.db.update_frame(job["id"], 2, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "gone.png"))  # своя дыра без файла

    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()  # максимизируем шанс на interleaving
        qm.owner_completion_check(job["id"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    out = qm.db.get_job(job["id"])
    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    assert not (out["status"] == JobStatus.DONE.value
                and frames[2]["status"] == FrameStatus.PENDING.value), \
        "задача закрыта DONE с несуществующим кадром — гонка не сериализована"
    # детерминированный исход под локом: ровно один поток вылечил дыру
    assert out["status"] == JobStatus.QUEUED.value
    assert frames[2]["status"] == FrameStatus.PENDING.value


@pytest.mark.parametrize("remote_status", ["PENDING", "RENDERING"])
async def test_ladder_keeps_rendering_when_pending_frames_under_live_claims(qm, remote_status):
    # свой проход кончился (code 0), но остались PENDING-кадры целиком под
    # живыми чужими клеймами — статус остаётся RENDERING, без ERROR
    from rman.net.claims import ClaimsRuntime

    class PartialRunner(ScriptedRunner):
        """Рендерит только кадр 1 и завершается кодом 0 — кадр 2 остаётся
        PENDING (якобы дорабатывается чужим воркером)."""
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("fake log", encoding="utf-8")
            out_dir = self.log_path.parent.parent / "out"   # <data_dir>/out
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / "f_0001.png"
            path.write_bytes(b"x")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(path)})
            await asyncio.sleep(0)
            return 0

    qm.node_id = "aaa"
    qm.runner_factory = PartialRunner
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus)
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")
    now = time.time()
    qm.db.upsert_peer("bbb", "B", "1.2.3.4", 8720, now, "{}")
    qm.db.upsert_claim(job["id"], 2, "bbb", now)
    qm.db.update_frame(job["id"], 2, status=remote_status)

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        await asyncio.sleep(0.02)
        if qm.job_out(job["id"])["frames_done"] == 1:
            break
    await asyncio.sleep(0.2)  # дать finally-блоку отработать

    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.RENDERING
    assert out["error"] is None
    frames = {f["frame"]: f for f in qm.db.frames(job["id"])}
    assert frames[1]["status"] == FrameStatus.DONE
    assert frames[2]["status"] == remote_status

    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)


async def test_run_loop_does_not_execute_foreign_job(qm):
    # ключевой гейт Task 4: _next_job ВЫБИРАЕТ чужую задачу (гейты пройдены),
    # но run_loop её НЕ запускает (реальный рендер чужой — Task 5) и НИ РАЗУ
    # не трогает её статус — задачу закрывает владелец
    qm.node_id = "aaa"
    qm.online = lambda: True
    job = _make_foreign_job(qm)
    assert qm._next_job() is not None  # планировщик её видит кандидатом

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(20):
        await asyncio.sleep(0.02)
    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)

    out = qm.db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value  # не RENDERING/DONE/ERROR
    assert job["id"] in qm._skip_until       # отложена, чтобы цикл не крутился
    assert ScriptedRunner.instances == []    # Blender по чужой задаче не запускался


async def test_ladder_errors_when_pending_frames_without_live_claims(qm):
    # компаньон к ladder-тесту: свой проход кончился (code 0), остались PENDING
    # кадры, но живых чужих клеймов НЕТ — это не «воркеры дорабатывают», а
    # реальная недоделка: задача уходит в ERROR, а не висит в RENDERING.
    # PartialRunner никогда не сдвигает дыру (кадр 2) — исчерпывает
    # MAX_RENDER_PASSES внутри _run_job; это единственный способ дойти до
    # code==0 с оставшимся PENDING-кадром без единого крашa Blender.
    # Различающая проверка (иначе тест зелёный и без предохранителя — ERROR
    # приходит по стороннему пути, когда qm.stop() убивает раннер и последний
    # проход возвращает ненулевой код): бьём тест на кол-ве созданных
    # PartialRunner-инстансов (без предохранителя _settle_own_job вернул бы
    # QUEUED, планировщик тут же перезапустил бы _run_job — новые 5 попыток
    # MAX_RENDER_PASSES на каждый круг, busy-loop) и на тексте ошибки — она
    # обязана быть именно про исчерпанные попытки, а не про код завершения
    # раннера, убитого извне.
    from rman.net.claims import ClaimsRuntime

    class PartialRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("fake log", encoding="utf-8")
            out_dir = self.log_path.parent.parent / "out"   # <data_dir>/out
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / "f_0001.png"
            path.write_bytes(b"x")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(path)})
            await asyncio.sleep(0)
            return 0

    qm.node_id = "aaa"
    qm.runner_factory = PartialRunner
    qm.claims = ClaimsRuntime(qm.db, "aaa", qm.bus)  # клеймов нет вообще
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_job(job["id"], _from_network=True, owner_id="aaa")

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        await asyncio.sleep(0.02)
        if qm.job_out(job["id"])["status"] in (JobStatus.ERROR, JobStatus.DONE):
            break
        # без предохранителя MAX_RENDER_PASSES/last_error задача уходила бы в
        # QUEUED и планировщик тут же перезапускал бы _run_job — busy-loop,
        # который создаёт новые PartialRunner-инстансы без остановки; с
        # предохранителем единственный проход исчерпывает ровно
        # MAX_RENDER_PASSES попыток и уходит в ERROR
        assert len(ScriptedRunner.instances) <= MAX_RENDER_PASSES + 1, (
            "MAX_RENDER_PASSES не остановил busy-loop — раннеры плодятся "
            "без ограничения")
    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)

    out = qm.job_out(job["id"])
    assert out["status"] == JobStatus.ERROR
    assert out["error"] is not None
    # ошибка обязана быть именно от предохранителя MAX_RENDER_PASSES, а не от
    # стороннего кода завершения раннера, убитого через qm.stop()
    assert f"{MAX_RENDER_PASSES} попыток" in out["error"], (
        f"неожиданный текст ошибки: {out['error']!r}")


async def test_foreign_job_renders_from_prepared_work_dir(qm, tmp_path, monkeypatch):
    # Task 5: чужая задача с успешной (замоканной) подготовкой рендерится по
    # blend из work_dir и пишет вывод в work_dir/out — проверяем argv раннера
    from rman import config, render_device
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    config.save_settings({"render_device": "CPU"})
    qm.node_id = "aaa"
    qm.online = lambda: True
    work_dir = tmp_path / "work" / "jobX"
    exe = tmp_path / "bl" / "blender.exe"
    monkeypatch.setattr("rman.queue_manager.prepare_remote_job",
                        lambda job, **k: (exe, work_dir))
    foreign = _make_foreign_job(qm, frame_start=1, frame_end=2)

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        await asyncio.sleep(0.02)
        if ScriptedRunner.instances:
            break
    await asyncio.sleep(0.1)
    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)

    assert ScriptedRunner.instances, "раннер по чужой задаче не запустился"
    argv = ScriptedRunner.instances[-1].argv
    assert argv[0] == str(exe)                       # Blender из подготовки
    assert str(work_dir / "s.blend") in argv          # blend = work_dir/<manifest[0].relpath>
    oi = argv.index("-o")
    assert argv[oi + 1] == str(work_dir / "out" / "frame_####")  # вывод в work_dir/out
    assert render_device.build_script("CPU") in argv  # локальная настройка воркера
    # воркер НЕ закрывает чужую задачу — она осталась RENDERING (не DONE)
    assert qm.db.get_job(foreign["id"])["status"] == JobStatus.RENDERING.value


async def test_foreign_prepare_failure_skips_and_takes_own(qm, tmp_path, monkeypatch):
    # Task 5: отказ подготовки → чужая задача локально пропущена (_skip_until),
    # НЕ переведена в ERROR, а планировщик берёт свою задачу
    qm.node_id = "aaa"
    qm.online = lambda: True
    monkeypatch.setattr("rman.queue_manager.prepare_remote_job",
                        lambda job, **k: (None, "Не удалось получить Blender 5.2"))
    foreign = _make_foreign_job(qm, frame_start=1, frame_end=1)
    own = add(qm, blend_path="C:/own.blend", frame_start=1, frame_end=1)
    # чужая идёт раньше своей по sort_order — планировщик пробует её первой
    qm.db.update_job(foreign["id"], sort_order=qm.db.get_job(own["id"])["sort_order"] - 1)

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        await asyncio.sleep(0.02)
        if qm.job_out(own["id"])["status"] == JobStatus.DONE:
            break
    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)

    assert qm.job_out(own["id"])["status"] == JobStatus.DONE      # своя отрендерена
    assert qm.db.get_job(foreign["id"])["status"] == JobStatus.QUEUED.value  # НЕ ERROR
    assert foreign["id"] in qm._skip_until                        # локально отложена
    # чужая не рендерилась: её кадры всё ещё PENDING, раннер был только по своей
    assert all(f["status"] == FrameStatus.PENDING.value
               for f in qm.db.frames(foreign["id"]))
    assert all("own.blend" in r.argv[2] for r in ScriptedRunner.instances)


async def test_foreign_render_crash_keeps_frame_and_backs_off(qm, tmp_path, monkeypatch):
    # Task 5 F1/F2: краш чужого рендера НЕ метит кадр FAILED и НЕ реплицирует его
    # владельцу (терминальным статусом кадра владеет владелец) — кадр локально в
    # PENDING; задача откладывается с бэкоффом, а не долбится в цикле и не ERROR
    class CrashRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("fake log", encoding="utf-8")
            on_event({"type": "frame", "frame": 1})  # начал кадр 1
            await asyncio.sleep(0)
            return 1  # аварийный выход, кадр не сохранён

    qm.node_id = "aaa"
    qm.online = lambda: True
    qm.runner_factory = CrashRunner
    work_dir = tmp_path / "work" / "jobX"
    monkeypatch.setattr("rman.queue_manager.prepare_remote_job",
                        lambda job, **k: (tmp_path / "b.exe", work_dir))
    foreign = _make_foreign_job(qm, frame_start=1, frame_end=2)

    repl = []
    qm.bus.subscribe(lambda e: repl.append(e) if e["type"] == "frame_repl" else None)

    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    for _ in range(200):
        await asyncio.sleep(0.02)
        if foreign["id"] in qm._skip_until:
            break
    qm.stop()
    await asyncio.wait_for(loop_task, timeout=5)

    frames = qm.db.frames(foreign["id"])
    assert all(f["status"] != FrameStatus.FAILED.value for f in frames)   # кадр не FAILED
    assert all(e["fields"].get("status") != FrameStatus.FAILED.value      # FAILED не реплицирован
               for e in repl)
    assert foreign["id"] in qm._skip_until                                # отложена с бэкоффом
    assert qm.db.get_job(foreign["id"])["status"] != JobStatus.ERROR.value  # не ERROR у воркера


async def test_disabled_job_not_picked(qm):
    job = add(qm)
    qm.db.update_job(job["id"], enabled=0)
    qm.set_render_on(True)
    await run_until_idle(qm, timeout=1.0)
    assert qm.job_out(job["id"])["status"] == JobStatus.QUEUED  # не отрендерилась


async def test_set_job_enabled_false_stops_active(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "x", runner_factory=SlowRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    m.set_render_on(True)
    loop = asyncio.create_task(m.run_loop())
    for _ in range(100):
        await asyncio.sleep(0.02)
        if m._active_job_id == job["id"]:
            break
    m.set_job_enabled(job["id"], False)
    await asyncio.sleep(0.1)
    m.stop()
    await loop
    assert db.get_job(job["id"])["enabled"] == 0
    assert db.get_job(job["id"])["status"] == JobStatus.QUEUED.value


def test_add_job_created_disabled(tmp_path, monkeypatch):
    # approval gate: файл, добавленный через UI (add_job), должен требовать
    # явного первого апрува — не рендерится, пока не включили
    qm, db = _make_qm(tmp_path, lambda p: PROBE_DATA, monkeypatch)
    job = qm.add_job("C:/x.blend")
    assert job["enabled"] == 0
    assert db.get_job(job["id"])["enabled"] == 0


async def test_added_disabled_job_not_picked_until_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "aj.sqlite3")
    ScriptedRunner.instances = []
    qm = QueueManager(db, data_dir=tmp_path,
                      resolve_blender=lambda bid: "C:/fake/blender.exe",
                      runner_factory=ScriptedRunner, probe=lambda p: PROBE_DATA,
                      suggest_blender=lambda v: "b44")
    job = qm.add_job("C:/x.blend")
    _wait_status(db, job["id"], {JobStatus.QUEUED.value})  # анализ завершился
    qm.set_render_on(True)
    loop_task = asyncio.create_task(qm.run_loop())
    await asyncio.sleep(0.3)
    assert qm.job_out(job["id"])["status"] == JobStatus.QUEUED  # не отрендерилась
    qm.set_job_enabled(job["id"], True)
    deadline = asyncio.get_event_loop().time() + 5.0
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(0.02)
        if qm.job_out(job["id"])["status"] == JobStatus.DONE:
            break
    qm.stop()
    await loop_task
    assert qm.job_out(job["id"])["status"] == JobStatus.DONE


def test_set_job_enabled_true_also_approves(tmp_path):
    db = Database(tmp_path / "ap.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    assert db.get_job(job["id"])["approved"] == 0
    qm.set_job_enabled(job["id"], True)
    row = db.get_job(job["id"])
    assert row["enabled"] == 1
    assert row["approved"] == 1


def test_set_job_enabled_false_does_not_clear_approved(tmp_path):
    db = Database(tmp_path / "ap2.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    qm.set_job_enabled(job["id"], True)
    qm.set_job_enabled(job["id"], False)
    row = db.get_job(job["id"])
    assert row["enabled"] == 0
    assert row["approved"] == 1  # монотонное 0->1: выключение не откатывает


async def test_stop_foreign_job_kills_active_and_skips(tmp_path):
    # владелец сообщил (через on_drop доставки), что задача больше не наша:
    # активный рендер гасится, задача откладывается локально через _skip_until
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path,
                     resolve_blender=lambda bid: "x", runner_factory=SlowRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    m.set_render_on(True)
    loop = asyncio.create_task(m.run_loop())
    for _ in range(100):
        await asyncio.sleep(0.02)
        if m._active_job_id == job["id"]:
            break
    assert m._active_job_id == job["id"]
    runner = m._active_runner
    m._stop_foreign_job(job["id"])
    assert m._pause_requested is True
    assert runner.killed is True
    assert job["id"] in m._skip_until
    await asyncio.sleep(0.1)
    m.stop()
    await loop


def test_paused_removed_from_enum():
    assert not hasattr(JobStatus, "PAUSED")


# --- автоупаковка внешних ресурсов (спека 2026-07-22-auto-pack) ---

def probe_with_deps(deps, scenes=None):
    """probe-стаб: сцены валидные, deps задаются per-вызов; вторым вызовом
    (re-probe копии) возвращает чистые deps — см. packing_qm."""
    return {"scenes": scenes or [{
        "name": "Scene", "frame_start": 1, "frame_end": 2, "camera": None,
        "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
    }], "active_scene": "Scene", "deps": deps, "file_version": None}


@pytest.fixture
def packing_qm(tmp_path):
    """qm с probe/pack-стабами: первый probe — deps с абсолютным путём
    (варнинг «Абсолютный путь»), probe упакованной копии — без deps."""
    db = Database(tmp_path / "q.sqlite3")
    calls = {"pack": [], "probe": []}

    def probe(path):
        calls["probe"].append(path)
        # именно packed-копия (data_dir/packed/<job_id>.blend), а не просто
        # случайное вхождение подстроки «packed» где-то в tmp_path теста
        if Path(path).parent.name == "packed":
            return probe_with_deps([])
        return probe_with_deps(["C:/elsewhere/hdri.exr"])

    def pack(blend_path, out_path):
        calls["pack"].append((blend_path, out_path))
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"packed-copy")

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=probe, pack=pack)
    m.calls = calls
    yield m
    m.stop()


def make_blend(tmp_path) -> Path:
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    blend = d / "scene.blend"
    blend.write_bytes(b"blend-bytes")
    return blend


def test_autopack_success_builds_manifest_from_copy(packing_qm, tmp_path):
    blend = make_blend(tmp_path)
    job = packing_qm.db.create_job_analyzing(str(blend))
    packing_qm._analyze_job(job["id"])
    out = packing_qm.db.get_job(job["id"])
    assert out["status"] == "QUEUED"
    assert out["warnings_json"] is None
    packed = tmp_path / "packed" / f"{job['id']}.blend"
    assert out["packed_blend_path"] == str(packed)
    assert packed.is_file()
    manifest = json.loads(out["manifest_json"])
    assert manifest[0]["relpath"] == f"{job['id']}.blend"
    assert len(packing_qm.calls["pack"]) == 1
    # re-probe шёл по копии
    assert any("packed" in str(p) for p in packing_qm.calls["probe"])


def test_autopack_residual_warnings_stay_local(tmp_path):
    # упаковка прошла, но у копии остался нерешаемый варнинг (файл не найден)
    db = Database(tmp_path / "q.sqlite3")

    def probe(path):
        # именно packed-копия, а не случайное вхождение подстроки «packed»
        # где-то в tmp_path теста
        if Path(path).parent.name == "packed":
            return probe_with_deps(["//missing_tex.png"])  # нет на диске
        return probe_with_deps(["C:/elsewhere/hdri.exr"])

    def pack(blend_path, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"packed-copy")

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=probe, pack=pack)
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == "QUEUED"
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    assert "не найден" in out["warnings_json"]
    assert out["packed_blend_path"] is None
    assert not (tmp_path / "packed" / f"{job['id']}.blend").exists()
    m.stop()


def test_autopack_failure_keeps_original_warnings(tmp_path):
    from rman.blend_pack import PackError
    db = Database(tmp_path / "q.sqlite3")

    def pack(blend_path, out_path):
        raise PackError("Blender упал")

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=lambda p: probe_with_deps(["C:/elsewhere/hdri.exr"]),
                     pack=pack)
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == "QUEUED"
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    warnings = json.loads(out["warnings_json"])
    assert any(w.startswith("Абсолютный путь") for w in warnings)
    assert any("Автоупаковка не удалась" in w for w in warnings)
    assert out["packed_blend_path"] is None
    m.stop()


def test_no_pack_injected_keeps_old_behavior(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=lambda p: probe_with_deps(["C:/elsewhere/hdri.exr"]))
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    assert "Абсолютный путь" in out["warnings_json"]
    assert out["packed_blend_path"] is None
    m.stop()


def test_unpackable_warnings_do_not_trigger_pack(tmp_path):
    # только «Файл не найден» — упаковка не лечит, pack не зовём
    db = Database(tmp_path / "q.sqlite3")
    calls = []

    def pack(blend_path, out_path):
        calls.append(out_path)

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=lambda p: probe_with_deps(["//missing_tex.png"]),
                     pack=pack)
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    assert calls == []
    assert "не найден" in db.get_job(job["id"])["warnings_json"]
    m.stop()


def test_delete_job_removes_packed_copy(packing_qm, tmp_path):
    blend = make_blend(tmp_path)
    job = packing_qm.db.create_job_analyzing(str(blend))
    packing_qm._analyze_job(job["id"])
    packed = tmp_path / "packed" / f"{job['id']}.blend"
    assert packed.is_file()
    packing_qm.delete_job(job["id"])
    assert not packed.exists()


def test_startup_sweep_removes_orphan_packed(tmp_path):
    db = Database(tmp_path / "q.sqlite3")
    packed_dir = tmp_path / "packed"
    packed_dir.mkdir()
    orphan = packed_dir / "deadbeef.blend"
    orphan.write_bytes(b"x")
    job = db.create_job("C:/x/s.blend", "Scene", 1, 3)
    alive = packed_dir / f"{job['id']}.blend"
    alive.write_bytes(b"y")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x")
    assert not orphan.exists()
    assert alive.exists()
    m.stop()


def test_analysis_phase_visible_and_cleared(packing_qm, tmp_path):
    # во время упаковки job_out отдаёт local_phase «упаковка…», после — None
    blend = make_blend(tmp_path)
    job = packing_qm.db.create_job_analyzing(str(blend))
    seen_phases = []
    orig_pack = packing_qm.pack

    def spying_pack(blend_path, out_path):
        seen_phases.append(packing_qm.job_out(job["id"])["local_phase"])
        orig_pack(blend_path, out_path)

    packing_qm.pack = spying_pack
    packing_qm._analyze_job(job["id"])
    assert seen_phases and seen_phases[0]  # фаза стояла во время pack
    assert packing_qm.job_out(job["id"])["local_phase"] is None  # снята


def test_clean_reanalyze_removes_stale_packed_copy(packing_qm, tmp_path):
    # задача была упакована; юзер починил пути в оригинале → повторный анализ
    # без варнингов должен убрать устаревшую копию, а не копить её до рестарта
    blend = make_blend(tmp_path)
    job = packing_qm.db.create_job_analyzing(str(blend))
    packing_qm._analyze_job(job["id"])
    packed = tmp_path / "packed" / f"{job['id']}.blend"
    assert packed.is_file()
    packing_qm.probe = lambda p: probe_with_deps([])  # пути починены
    packing_qm.db.update_job(job["id"], status="ANALYZING")
    packing_qm._analyze_job(job["id"])
    out = packing_qm.db.get_job(job["id"])
    assert out["packed_blend_path"] is None
    assert not packed.exists()


def test_analysis_concurrency_limited(tmp_path, monkeypatch):
    """N добавленных файлов НЕ должны поднимать N Blender'ов разом: анализ
    грузит всю сцену, без лимита это кладёт машину (лишние ждут слот)."""
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()
    release = threading.Event()

    def probe(path):
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        release.wait(3.0)
        with lock:
            live["now"] -= 1
        return PROBE_DATA

    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "c.sqlite3")
    qm = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "blender",
                      probe=probe, suggest_blender=lambda v: "b44",
                      max_concurrent_analysis=1)
    jobs = [qm.add_job(f"C:/x{i}.blend") for i in range(3)]
    time.sleep(0.3)                 # дать потокам стартовать
    assert live["peak"] == 1        # одновременно идёт не больше одного анализа
    release.set()
    for j in jobs:
        _wait_status(db, j["id"], {"QUEUED"})


def test_delete_job_clears_work_dir(tmp_path, monkeypatch):
    """Рабочая папка чужой задачи весит как весь проект — удаление задачи
    должно её сносить (раньше не сносилось никогда)."""
    qm, db = _make_qm(tmp_path, lambda p: PROBE_DATA, monkeypatch)
    job = qm.add_job("C:/x.blend")
    _wait_status(db, job["id"], {"QUEUED"})
    work = tmp_path / "work" / job["id"]
    work.mkdir(parents=True)
    (work / "downloaded.blend").write_bytes(b"x" * 32)
    qm.delete_job(job["id"])
    assert not work.exists()


def test_startup_sweep_clears_orphan_work_and_pack_tmp(tmp_path, monkeypatch):
    """Свип на старте: сироты work/ и .tmp-огрызки оборванной упаковки."""
    monkeypatch.setenv("RMAN_DATA_DIR", str(tmp_path))
    db = Database(tmp_path / "s.sqlite3")
    job = db.create_job_analyzing("C:/keep.blend")
    (tmp_path / "work" / job["id"]).mkdir(parents=True)
    (tmp_path / "work" / "gone-job").mkdir(parents=True)
    (tmp_path / "packed").mkdir(parents=True)
    (tmp_path / "packed" / "gone-job.blend").write_bytes(b"x")
    (tmp_path / "packed" / f"{job['id']}.blend.tmp").write_bytes(b"x")

    QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x")

    assert (tmp_path / "work" / job["id"]).exists()        # живая задача — цела
    assert not (tmp_path / "work" / "gone-job").exists()   # сирота снесён
    assert not (tmp_path / "packed" / "gone-job.blend").exists()
    assert not (tmp_path / "packed" / f"{job['id']}.blend.tmp").exists()


def test_format_frame_ranges():
    from rman.queue_manager import format_frame_ranges
    assert format_frame_ranges([]) == ""
    assert format_frame_ranges([7]) == "7"
    assert format_frame_ranges([340, 342, 343, 344]) == "340, 342–344"


async def test_failed_frame_blocks_done(qm):
    """Critical: задача с FAILED-кадром не имеет права стать DONE."""
    job = add(qm, frame_start=1, frame_end=3)
    for fr in (1, 2):
        qm.db.update_frame(job["id"], fr, status=FrameStatus.DONE.value,
                           output_file=str(qm.data_dir / "f.png"))
    (qm.data_dir / "f.png").write_bytes(b"x")
    qm.db.update_frame(job["id"], 3, status=FrameStatus.FAILED.value)
    qm._settle_own_job(job["id"])
    j = qm.db.get_job(job["id"])
    assert j["status"] == JobStatus.ERROR.value
    assert "3" in (j["error"] or "")


async def test_retry_resets_failed_frames(qm):
    job = add(qm, frame_start=1, frame_end=3)
    qm.db.update_frame(job["id"], 2, status=FrameStatus.FAILED.value)
    events = []
    qm.bus.subscribe(events.append)
    qm.retry_job(job["id"])
    frames = {f["frame"]: f["status"] for f in qm.db.frames(job["id"])}
    assert frames[2] == FrameStatus.PENDING.value
    assert qm.db.get_job(job["id"])["status"] == JobStatus.QUEUED.value
    assert any(e.get("type") == "frame_repl" and e.get("frame") == 2
               for e in events), "сброс должен уехать в реплику"


async def test_retry_then_render_completes_the_hole(qm):
    """Сквозной сценарий бага: упавшая задача после «Повторить» должна
    дорендериться, а не закрыться мгновенно как выполненная."""
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.FAILED.value)
    qm.db.update_frame(job["id"], 2, status=FrameStatus.FAILED.value)
    qm.db.update_job(job["id"], status=JobStatus.ERROR.value, error="упало")
    qm.retry_job(job["id"])
    qm.set_render_on(True)
    await run_until_idle(qm)
    j = qm.db.get_job(job["id"])
    assert j["status"] == JobStatus.DONE.value
    assert all(f["status"] == FrameStatus.DONE.value
               for f in qm.db.frames(job["id"]))


async def test_early_exit_does_not_close_job_with_failed(qm):
    """Ранний выход _run_job (нет PENDING) на задаче с FAILED — не DONE."""
    job = add(qm, frame_start=1, frame_end=2)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value,
                       output_file=str(qm.data_dir / "f.png"))
    (qm.data_dir / "f.png").write_bytes(b"x")
    qm.db.update_frame(job["id"], 2, status=FrameStatus.FAILED.value)
    await qm._run_job(qm.db.get_job(job["id"]))
    assert qm.db.get_job(job["id"])["status"] != JobStatus.DONE.value


async def test_heal_skips_frames_when_output_dir_is_gone(qm, tmp_path):
    """Отвалившаяся папка вывода — не повод перерендерить всю задачу."""
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "nosuchdir" / "f.png"))
    assert qm._heal_missing_local_frames(job["id"]) is False
    assert qm.db.frames(job["id"])[0]["status"] == FrameStatus.DONE.value


async def test_owner_completion_check_stays_open_when_output_dir_is_gone(qm, tmp_path):
    """Гейт закрытия: все кадры DONE, но папка вывода целиком недоступна
    (отвалившаяся сетевая шара) — задача НЕ должна закрыться как DONE, пока
    ни один файл физически не виден. _heal_missing_local_frames корректно
    не откатывает такой кадр (см. тест выше), но раньше это означало, что
    owner_completion_check шёл дальше и закрывал задачу DONE без единого
    файла на диске — ровно то, против чего гейт существует."""
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value,
                       output_file=str(tmp_path / "nosuchdir" / "f.png"))
    qm.owner_completion_check(job["id"])
    assert qm.db.get_job(job["id"])["status"] != JobStatus.DONE.value


async def test_saved_prefers_main_output_dir(tmp_path):
    """Нода File Output пишет свой файл и тоже печатает Saved: — основной
    кадр не должен подменяться файлом прохода."""
    out = tmp_path / "out"
    passes = tmp_path / "passes"
    out.mkdir(); passes.mkdir()

    class TwoSavesRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            main = out / "f_0001.png"
            main.write_bytes(b"main")
            (passes / "depth_0001.png").write_bytes(b"depth")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(main)})
            on_event({"type": "saved", "path": str(passes / "depth_0001.png")})
            return 0

    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=TwoSavesRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 1,
                        output_override=str(out / "f_####"))
    m.set_render_on(True)
    await run_until_idle(m)
    assert Path(db.frames(job["id"])[0]["output_file"]).name == "f_0001.png"


async def test_saved_pass_before_main_all_effects(tmp_path):
    """Реально наблюдавшийся порядок «проход → основной» (эксперимент,
    task-4-report.md: файл ноды File Output печатает Saved: РАНЬШЕ основного
    кадра). Проверяет все три эффекта из брифа ревью Task 4:
    1. output_file кадра — основной файл, не проход;
    2. rendered не задвоен (виден в тексте примечания owner-задачи);
    3. в доставку владельцу ушёл именно основной файл, а не проход."""

    # --- часть 1 (своя задача): output_file и rendered/примечание ---
    out = tmp_path / "own" / "out"
    passes = tmp_path / "own" / "passes"
    out.mkdir(parents=True); passes.mkdir(parents=True)
    (out / "f_0001.png").write_bytes(b"already-there")  # кадр 1 уже готов — skip

    class OwnRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "skipped", "frame": 1, "path": str(out / "f_0001.png")})
            on_event({"type": "frame", "frame": 2})
            depth = passes / "depth_0002.png"
            depth.write_bytes(b"depth")
            on_event({"type": "saved", "path": str(depth)})   # проход — первым
            main2 = out / "f_0002.png"
            main2.write_bytes(b"main2")
            on_event({"type": "saved", "path": str(main2)})   # основной — вторым
            return 0

    db = Database(tmp_path / "own.sqlite3")
    m = QueueManager(db, data_dir=tmp_path / "own_data",
                     resolve_blender=lambda b: "x", runner_factory=OwnRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 2,
                        output_override=str(out / "f_####"))
    m.set_render_on(True)
    await run_until_idle(m)

    frames = {f["frame"]: f for f in db.frames(job["id"])}
    assert Path(frames[2]["output_file"]).name == "f_0002.png"  # (1) основной файл
    final = db.get_job(job["id"])
    assert final["status"] == JobStatus.DONE.value
    assert final["error"] == (
        "Отрендерено кадров: 1, пропущено уже существующих: 1."), (
        f"rendered задвоен файлом прохода: {final['error']!r}")  # (2) rendered не задвоен

    # --- часть 2 (чужая задача): доставка получает основной файл ---
    out2 = tmp_path / "foreign" / "out"
    passes2 = tmp_path / "foreign" / "passes"
    out2.mkdir(parents=True); passes2.mkdir(parents=True)

    class ForeignRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            depth = passes2 / "depth_0001.png"
            depth.write_bytes(b"depth")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(depth)})   # проход — первым
            main = out2 / "frame_0001.png"
            main.write_bytes(b"main")
            on_event({"type": "saved", "path": str(main)})    # основной — вторым
            return 0

    class FakeDelivery:
        def __init__(self):
            self.calls: list[Path] = []

        def add(self, job_id, frame, path, owner, generation=0):
            self.calls.append(Path(path))

        def pending_count(self, job_id=None):
            return len(self.calls)

    fdb = Database(tmp_path / "foreign.sqlite3")
    fm = QueueManager(fdb, data_dir=tmp_path / "foreign_data",
                      resolve_blender=lambda b: "x", runner_factory=ForeignRunner)
    fm.node_id = "aaa"
    fm.peers_provider = lambda: [{"node_id": "bbb", "address": "1.2.3.4",
                                 "api_port": 8720}]
    fake_delivery = FakeDelivery()
    fm.delivery = fake_delivery
    fjob = fdb.create_job("C:/x/s.blend", "Scene", 1, 1)
    fdb.update_job(fjob["id"], _from_network=True, owner_id="bbb",
                   manifest_json=json.dumps(
                       [{"relpath": "s.blend", "sha256": "h", "size": 1}]))
    fjob = fdb.get_job(fjob["id"])
    await fm._run_job(fjob, prepared=(Path("x/blender.exe"), tmp_path / "foreign"))

    assert len(fake_delivery.calls) == 1                     # ровно одна доставка (не задвоена)
    assert fake_delivery.calls[0].name == "frame_0001.png"   # (3) основной, не проход


async def test_saved_same_dir_different_name_prefers_main(tmp_path):
    """Находка 4: нода File Output пишет в ТОТ ЖЕ каталог, что и основной
    вывод, но под другим именем — различение по каталогу слишком грубое,
    кадр должен закрыться основным файлом по ИМЕНИ, а не по каталогу.

    Порядок здесь — основной ПЕРВЫМ, проход ВТОРЫМ (нарочно, а не как в
    остальных тестах этого файла): различение только по каталогу считает
    ЛЮБОЙ Saved: в этом каталоге основным и безусловно перезаписывает
    output_file — со старой логикой это последний-выигрывает и наблюдаемо
    ломается именно тогда, когда файл прохода приходит ПОСЛЕ уже закрытого
    основного кадра (при обратном порядке результат совпадал бы случайно)."""
    out = tmp_path / "out"
    out.mkdir()

    class SameDirRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            main = out / "f_0001.png"
            depth = out / "depth_0001.png"   # тот же каталог, другое имя
            main.write_bytes(b"main")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(main)})   # основной — первым
            depth.write_bytes(b"depth")
            on_event({"type": "saved", "path": str(depth)})  # проход — вторым
            return 0

    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=SameDirRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 1,
                        output_override=str(out / "f_####"))
    m.set_render_on(True)
    await run_until_idle(m)
    assert Path(db.frames(job["id"])[0]["output_file"]).name == "f_0001.png"


async def test_saved_pass_only_flushes_on_frame_change(tmp_path):
    """Находка B(а) ре-ревью: основной Saved: для кадра 1 так и не пришёл —
    только файл прохода. Кадр обязан закрыться этим файлом-фолбэком именно
    в момент СМЕНЫ кадра (событие "frame" с другим номером), а не потеряться
    навсегда (см. флаш в on_event/"frame" перед обновлением current_frame)."""
    out = tmp_path / "out"
    passes = tmp_path / "passes"
    out.mkdir(); passes.mkdir()

    class PassOnlyThenNextFrameRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            depth1 = passes / "depth_0001.png"
            depth1.write_bytes(b"depth1")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(depth1)})  # только проход — основной не придёт
            on_event({"type": "frame", "frame": 2})           # смена кадра — флаш кандидата кадра 1
            main2 = out / "f_0002.png"
            main2.write_bytes(b"main2")
            on_event({"type": "saved", "path": str(main2)})
            return 0

    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=PassOnlyThenNextFrameRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 2,
                        output_override=str(out / "f_####"))
    m.set_render_on(True)
    await run_until_idle(m)

    frames = {f["frame"]: f for f in db.frames(job["id"])}
    assert frames[1]["status"] == FrameStatus.DONE.value, (
        "кадр 1 не закрылся фолбэком на смене кадра — потерян навсегда")
    assert Path(frames[1]["output_file"]).name == "depth_0001.png"  # фолбэк — файл прохода
    assert Path(frames[2]["output_file"]).name == "f_0002.png"


async def test_saved_pass_only_flushes_at_end_of_pass(tmp_path):
    """Находка B(б) ре-ревью: основной Saved: для ПОСЛЕДНЕГО кадра прохода
    так и не пришёл (только файл прохода), и события смены кадра после него
    уже не будет (raннер завершается) — закрытие обязано случиться по
    завершении прохода (после возврата runner.run()), а не остаться висеть.
    Заодно проверяет, что rendered не потерян и не задвоен (текст
    примечания «Отрендерено кадров: 1»)."""
    out = tmp_path / "out"
    passes = tmp_path / "passes"
    out.mkdir(); passes.mkdir()
    (out / "f_0001.png").write_bytes(b"already-there")  # кадр 1 уже готов — skip

    class PassOnlyLastFrameRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "skipped", "frame": 1, "path": str(out / "f_0001.png")})
            on_event({"type": "frame", "frame": 2})
            depth2 = passes / "depth_0002.png"
            depth2.write_bytes(b"depth2")
            on_event({"type": "saved", "path": str(depth2)})  # только проход — и конец прохода
            return 0  # событий больше нет — флаш обязан случиться здесь

    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=PassOnlyLastFrameRunner)
    job = db.create_job("C:/x/s.blend", "Scene", 1, 2,
                        output_override=str(out / "f_####"))
    m.set_render_on(True)
    await run_until_idle(m)

    frames = {f["frame"]: f for f in db.frames(job["id"])}
    assert frames[2]["status"] == FrameStatus.DONE.value, (
        "кадр 2 не закрылся фолбэком по завершении прохода — потерян навсегда")
    assert Path(frames[2]["output_file"]).name == "depth_0002.png"  # фолбэк применён
    final = db.get_job(job["id"])
    assert final["status"] == JobStatus.DONE.value
    assert final["error"] == (
        "Отрендерено кадров: 1, пропущено уже существующих: 1."), (
        f"rendered потерян/задвоен: {final['error']!r}")


# --- Task 8: детект нод File Output композитора ---

def probe_with_file_outputs(file_outputs, composite_linked=True, deps=None):
    """probe-стаб: одна сцена с заданными file_outputs/composite_linked —
    полями, которые в реальном probe_script.py строит _scene_compositor_info
    (см. task-8-report.md, эксперимент на фактическом Blender 5.1.2)."""
    return {"scenes": [{
        "name": "Scene", "frame_start": 1, "frame_end": 2, "camera": None,
        "engine": "CYCLES", "output_path": "//out/", "file_format": "PNG",
        "file_outputs": file_outputs, "composite_linked": composite_linked,
    }], "active_scene": "Scene", "deps": deps or [], "file_version": None}


def test_file_output_nodes_make_job_local_only(tmp_path):
    """Сцена с File Output не должна уезжать в сеть: воркер отдаёт только
    основной кадр, файлы нод потерялись бы молча."""
    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(
        db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
        probe=lambda p: probe_with_file_outputs(["C:/tmp/passes/"]))
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    warnings = json.loads(out["warnings_json"])
    assert any("File Output" in w for w in warnings)
    assert any("только на этом ПК" in w for w in warnings)
    m.stop()


def test_no_file_outputs_no_warning(tmp_path):
    # обычная сцена без нод File Output — ложных срабатываний нет
    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(
        db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
        probe=lambda p: probe_with_file_outputs([], composite_linked=True))
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value
    assert out["warnings_json"] is None
    assert out["manifest_json"] is not None
    m.stop()


def test_unlinked_composite_without_file_outputs_stays_local(tmp_path):
    """Фикс по ревью (Important): сцена без нод File Output, но с отвязанным
    основным выходом композитора — раньше warnings_json оставался пустым, и
    задача с выключенным (в _run_job) skip-existing уезжала в сеть, рискуя
    перерендерить владельцу готовые кадры и кадры под живыми чужими клеймами
    других узлов. Теперь composite_linked=False сам по себе даёт варнинг и
    держит задачу локальной, независимо от file_outputs."""
    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(
        db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
        probe=lambda p: probe_with_file_outputs([], composite_linked=False))
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    warnings = json.loads(out["warnings_json"])
    assert any("не подключён" in w for w in warnings)
    assert any("только на этом ПК" in w for w in warnings)
    m.stop()


def test_composite_unlinked_warning_survives_autopack(tmp_path):
    """Тот же сценарий выживания варнинга через автоупаковку (см.
    test_file_output_warning_survives_autopack), но для второго — composite
    unlinked — варнинга, и вместе с File Output варнингом одновременно."""
    db = Database(tmp_path / "q.sqlite3")

    def probe(path):
        if Path(path).parent.name == "packed":
            return probe_with_file_outputs(
                ["C:/tmp/passes/"], composite_linked=False, deps=[])
        return probe_with_file_outputs(
            ["C:/tmp/passes/"], composite_linked=False,
            deps=["C:/elsewhere/hdri.exr"])

    def pack(blend_path, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"packed-copy")

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=probe, pack=pack)
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value
    assert out["manifest_json"] is not None  # частичный (спека 2026-09-21)
    assert not QueueManager.network_allowed(out)
    warnings = json.loads(out["warnings_json"])
    assert any("File Output" in w for w in warnings)
    assert any("не подключён" in w for w in warnings)
    assert not any(w.startswith("Абсолютный путь") for w in warnings)
    m.stop()


def test_file_output_warning_survives_autopack(tmp_path):
    """Задача одновременно имеет ПАКУЕМЫЙ варнинг (абсолютный путь зависимости)
    и наш File Output варнинг: автоупаковка чинит путевой варнинг и строит
    manifest2 из build_manifest, который вообще не знает про File Output —
    без явного сохранения найденный по сцене варнинг молча потерялся бы."""
    db = Database(tmp_path / "q.sqlite3")

    def probe(path):
        if Path(path).parent.name == "packed":
            return probe_with_file_outputs(["C:/tmp/passes/"], deps=[])
        return probe_with_file_outputs(
            ["C:/tmp/passes/"], deps=["C:/elsewhere/hdri.exr"])

    def pack(blend_path, out_path):
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"packed-copy")

    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     probe=probe, pack=pack)
    blend = make_blend(tmp_path)
    job = db.create_job_analyzing(str(blend))
    m._analyze_job(job["id"])
    out = db.get_job(job["id"])
    assert out["status"] == JobStatus.QUEUED.value
    # задача всё равно остаётся локальной (спека 2026-09-21: манифест
    # сохраняется, но неисправимый варнинг network_allowed не пропускает)
    assert out["manifest_json"] is not None
    assert not QueueManager.network_allowed(out)
    warnings = json.loads(out["warnings_json"])
    assert any("File Output" in w for w in warnings), (
        "File Output варнинг потерян автоупаковкой пакуемого варнинга рядом")
    assert not any(w.startswith("Абсолютный путь") for w in warnings), (
        "путевой варнинг должен быть исправлен упаковкой"
    )
    m.stop()


async def test_unlinked_composite_disables_skip_existing(tmp_path):
    """Весь вывод через ноды: пропуск существующих кадров опасен — по
    render.filepath лежат только пустышки от use_placeholder."""
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     runner_factory=ScriptedRunner)
    job = add(m, frame_start=1, frame_end=1)
    scenes = json.loads(m.db.get_job(job["id"])["scenes_json"])
    scenes[0]["composite_linked"] = False
    m.db.update_job(job["id"], scenes_json=json.dumps(scenes, ensure_ascii=False))
    m.set_render_on(True)
    await run_until_idle(m)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert "use_placeholder = True" not in expr
    assert "use_overwrite = False" not in expr


async def test_linked_composite_keeps_skip_existing(tmp_path):
    # композитор линкован (или сцена не отдала composite_linked вовсе,
    # старый probe/кэш) — поведение по умолчанию не меняется
    db = Database(tmp_path / "q.sqlite3")
    ScriptedRunner.instances = []
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda bid: "x",
                     runner_factory=ScriptedRunner)
    job = add(m, frame_start=1, frame_end=1)
    m.set_render_on(True)
    await run_until_idle(m)
    assert ScriptedRunner.instances, "раннер не был создан"
    argv = ScriptedRunner.instances[0].argv
    expr = argv[argv.index("--python-expr") + 1]
    assert "use_placeholder = True" in expr
    assert "use_overwrite = False" in expr


async def test_delete_job_clears_log(qm):
    # лог задачи не удалялся при её удалении НИКОГДА — в отличие от превью,
    # packed-копии и рабочей папки
    job = add(qm)
    logs = qm.data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{job['id']}.log").write_text("лог", encoding="utf-8")
    (logs / f"{job['id']}.log.1").write_text("архив", encoding="utf-8")
    qm.delete_job(job["id"])
    assert not (logs / f"{job['id']}.log").exists()
    assert not (logs / f"{job['id']}.log.1").exists()


async def test_waiting_for_delivery_does_not_spin_the_scheduler(qm, tmp_path):
    """Critical финального ревью: своя QUEUED-задача, ждущая доставки, уходила
    в бесконечный цикл БЕЗ единого await — то есть вешала весь event loop
    вместе с API, WebSocket и UI. Ранний выход _run_job обязан выставить
    RENDERING явно: на этом пути задача ещё QUEUED."""
    qm.node_id = "me"
    qm.peers_provider = lambda: [{"node_id": "w1", "last_seen": time.time()}]
    job = add(qm, frame_start=1, frame_end=1)
    qm.db.update_job(job["id"], owner_id="me", status=JobStatus.QUEUED.value)
    # кадр добил чужой воркер: DONE приехал репликацией, файл — ещё нет
    qm.db.update_frame(job["id"], 1, status=FrameStatus.DONE.value,
                       node_id="w1", output_file=str(tmp_path / "never.png"))

    await qm._run_job(qm.db.get_job(job["id"]))

    assert qm.db.get_job(job["id"])["status"] == JobStatus.RENDERING.value
    picked = qm._next_job()
    assert picked is None or picked["id"] != job["id"], \
        "планировщик не должен выбирать ту же задачу снова — это остановка цикла"


async def test_saved_without_output_dir_keeps_last_path(tmp_path):
    """Ветка out_dir_r is None: побеждает ПОСЛЕДНИЙ saved, как было до Task 4.
    Мутация is_main=False -> True (откат фикса) закрывала бы кадр ПЕРВЫМ путём,
    то есть файлом прохода, который Blender печатает раньше основного."""
    passes = tmp_path / "passes"
    passes.mkdir()

    class TwoSavesRunner(ScriptedRunner):
        async def run(self, on_event) -> int:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text("x", encoding="utf-8")
            main = tmp_path / "main_0001.png"
            main.write_bytes(b"main")
            (passes / "depth_0001.png").write_bytes(b"depth")
            on_event({"type": "frame", "frame": 1})
            on_event({"type": "saved", "path": str(passes / "depth_0001.png")})
            on_event({"type": "saved", "path": str(main)})
            return 0

    db = Database(tmp_path / "q.sqlite3")
    m = QueueManager(db, data_dir=tmp_path, resolve_blender=lambda b: "x",
                     runner_factory=TwoSavesRunner)
    # ни output_override, ни output_path в сцене -> out_dir_r is None
    job = db.create_job("C:/x/s.blend", "Scene", 1, 1)
    m.set_render_on(True)
    await run_until_idle(m)
    assert Path(db.frames(job["id"])[0]["output_file"]).name == "main_0001.png"


# --- спека 2026-09-21: «всё равно рендерить по сети» (force_network) ---

def test_network_allowed_matrix():
    W = QueueManager
    path = ["Абсолютный путь: C:/tex.png", "Файл не найден: x",
            "Автоупаковка не удалась: Blender упал"]
    assert W.network_allowed({"warnings_json": None, "force_network": 0})
    assert W.network_allowed({"warnings_json": "[]", "force_network": 0})
    # путевые варнинги: закрыто без флага, открыто с флагом
    assert not W.network_allowed({"warnings_json": json.dumps(path), "force_network": 0})
    assert W.network_allowed({"warnings_json": json.dumps(path), "force_network": 1})
    # решение юзера (2-й заход 2026-09-21): флаг обходит ЛЮБЫЕ варнинги,
    # включая _UNFIXABLE — без флага они по-прежнему держат задачу локальной
    for w in W._UNFIXABLE_WARNINGS:
        assert not W.network_allowed(
            {"warnings_json": json.dumps([w]), "force_network": 0})
        assert W.network_allowed(
            {"warnings_json": json.dumps([w]), "force_network": 1})
        assert W.network_allowed(
            {"warnings_json": json.dumps([*path, w]), "force_network": 1})


def test_foreign_job_with_path_warning_picked_only_when_forced(qm):
    qm.online = lambda: True
    job = add(qm)
    qm.db.update_job(job["id"], owner_id="other-node",
                     status=JobStatus.QUEUED.value,
                     manifest_json=json.dumps([["a.blend", 1, 1]]),
                     warnings_json=json.dumps(["Файл не найден: x"]))
    assert qm._next_job() is None
    qm.db.update_job(job["id"], force_network=1)
    picked = qm._next_job()
    assert picked is not None and picked["id"] == job["id"]
    # неисправимый варнинг рядом — с флагом тоже берём (решение юзера)
    qm.db.update_job(job["id"], warnings_json=json.dumps(
        ["Файл не найден: x", QueueManager._EXTRA_ARGS_WARNING]))
    assert qm._next_job() is not None
    qm.db.update_job(job["id"], force_network=0)
    assert qm._next_job() is None


def test_job_out_exposes_force_network_bool(qm):
    job = add(qm)
    assert qm.job_out(job["id"])["force_network"] is False
    qm.db.update_job(job["id"], force_network=1)
    assert qm.job_out(job["id"])["force_network"] is True
