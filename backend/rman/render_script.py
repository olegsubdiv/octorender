"""Сборка пре-скрипта, который менеджер передаёт Blender через --python-expr.

Единственная точка, где мы навязываем рендеру своё поведение: пропуск уже
готовых кадров (механика дележа работы между узлами) и сохранение превью.
Все значения вставляются через repr() — в путях Windows обратные слэши.
"""

_SKIP_EXISTING = """
for _s in bpy.data.scenes:
    _s.render.use_overwrite = False
    _s.render.use_placeholder = True
"""

# Маркеры кадра для парсера лога (render_parse._RMAN_FRAME/_RMAN_SAVED):
# Blender 5.0.0 не печатает «Fra: N» в логе рендера (5.1.2 печатает), и без
# маркера менеджер не знал текущий кадр — ни прогресса, ни превью, ни
# RENDERING-кадра (лог worker 2026-09-21). render_pre зовётся перед
# каждым кадром анимации, render_write — после записи файла кадра. flush
# обязателен: stdout Blender в pipe буферизуется блоками, и маркер иначе
# доехал бы до менеджера с задержкой или вперемешку с чужими строками.
_FRAME_MARKERS = """
import sys as _rman_sys


def _rman_mark_frame(scene, depsgraph=None):
    try:
        print("RMAN_FRAME " + str(bpy.context.scene.frame_current), flush=True)
    except Exception:
        pass


def _rman_mark_write(scene, depsgraph=None):
    try:
        _cur = bpy.context.scene
        _p = _cur.render.frame_path(frame=_cur.frame_current)
        print("RMAN_SAVED " + repr(str(_p)), flush=True)
    except Exception:
        pass


bpy.app.handlers.render_pre.append(_rman_mark_frame)
bpy.app.handlers.render_write.append(_rman_mark_write)
"""


# render_write вызывается ПОСЛЕ того, как Blender реально записал файл кадра на
# диск (проверено экспериментом на живом Blender 5.1.2, см. task-6-report.md):
# scene.render.frame_path(frame=scene.frame_current) внутри обработчика уже
# совпадает с только что сохранённым файлом. Сработал ОСНОВНОЙ вариант из
# брифа — временная сцена-копия view_settings/display_settings с
# image_settings.file_format='JPEG': img.save_render(dst, scene=preview_scene)
# реально применяет view transform сцены (AgX/Filmic — картинка отличается от
# сохранения с другим view_transform) и пишет валидный JPEG, а не EXR.
# Фолбэк (подмена image_settings целевой сцены под try/finally) не
# понадобился — оставлен только в отчёте эксперимента как альтернатива.
#
# Этот блок навешивается ТОЛЬКО для EXR (см. build_pre_script/_run_job):
# для PNG/JPEG/TIFF/TGA/BMP файл на диске уже display-referred, и повторное
# применение view transform поверх уже применённого дало бы вторичный,
# плоский/десатурированный тон-мэппинг — для этих форматов превью остаётся
# прежним путём через PIL в api.py, который картинку не трогает.
#
# Сцена-приёмник цветовых настроек (_rman_preview_scene) создаётся ОДИН РАЗ,
# в теле пре-скрипта, ДО начала рендера — а не на каждый кадр внутри
# обработчика: мутация bpy.data (создание/удаление ID-датаблока) прямо в
# render_write на многокадровой анимации означала бы сотни/тысячи таких
# мутаций во время рендера, а падение там может быть нативным и не поймать
# его try/except (Python) не может. Цветовые настройки сцены за один проход
# Blender не меняются, так что переиспользование безопасно (проверено
# экспериментом на 3-кадровой анимации — все 3 превью получились валидными).
_PREVIEW_TEMPLATE = """
try:
    _rman_preview_scene = bpy.data.scenes.new("RmanPreviewScene")
    _rman_preview_scene.view_settings.view_transform = bpy.context.scene.view_settings.view_transform
    _rman_preview_scene.view_settings.look = bpy.context.scene.view_settings.look
    _rman_preview_scene.view_settings.exposure = bpy.context.scene.view_settings.exposure
    _rman_preview_scene.view_settings.gamma = bpy.context.scene.view_settings.gamma
    _rman_preview_scene.display_settings.display_device = bpy.context.scene.display_settings.display_device
    _rman_preview_scene.render.image_settings.file_format = 'JPEG'
    _rman_preview_scene.render.image_settings.quality = 80
    _rman_preview_scene.render.image_settings.color_mode = 'RGB'
except Exception:
    _rman_preview_scene = None


def _rman_preview_write(scene, depsgraph=None):
    try:
        if _rman_preview_scene is None:
            return
        import os
        cur = bpy.context.scene
        frame = cur.frame_current
        src = cur.render.frame_path(frame=frame)
        if not os.path.exists(src):
            return
        preview_dir = {preview_dir!r}
        job_id = {job_id!r}
        os.makedirs(preview_dir, exist_ok=True)
        img = bpy.data.images.load(src)
        try:
            w, h = img.size
            long_side = max(w, h)
            if long_side > 512:
                scale = 512 / long_side
                img.scale(max(1, round(w * scale)), max(1, round(h * scale)))
            dst = os.path.join(preview_dir, str(job_id) + "_" + str(frame) + ".jpg")
            img.save_render(dst, scene=_rman_preview_scene)
        finally:
            bpy.data.images.remove(img)
    except Exception:
        pass


bpy.app.handlers.render_write.append(_rman_preview_write)
"""


def _preview_block(preview_dir: str, job_id: str) -> str:
    return _PREVIEW_TEMPLATE.format(preview_dir=preview_dir, job_id=job_id)


def build_pre_script(*, skip_existing: bool = True,
                     preview_dir: str | None = None,
                     job_id: str | None = None) -> str:
    parts = ["import bpy", _FRAME_MARKERS.strip("\n")]
    if skip_existing:
        parts.append(_SKIP_EXISTING.strip("\n"))
    if preview_dir and job_id:
        parts.append(_preview_block(preview_dir, job_id))
    return "\n".join(parts) + "\n"
