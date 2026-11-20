"""Генератор вариантной части пре-скрипта (слой/камера/коллекции клона).

Правило проекта "данные реплицируются, код — никогда": этот модуль исполняется
локально на КАЖДОМ узле (доверенный код, приходит вместе с релизом), а по сети
между узлами едут только имена — view_layer/camera/collections_json задачи.
Генератор одинаков везде, поэтому его не нужно (и нельзя) реплицировать.

Как и в render_script.py, все подстановки идут через repr() (форматная
спецификация {!r}) — апострофы и прочие спецсимволы в именах Blender-объектов
не ломают сгенерированный код.
"""
import json
import textwrap

_LAYER_TEMPLATE = """_rman_names = [_vl.name for _vl in bpy.context.scene.view_layers]
if {view_layer!r} in _rman_names:
    for _vl in bpy.context.scene.view_layers:
        _vl.use = (_vl.name == {view_layer!r})
else:
    print('RMAN_VARIANT_MISS view_layer=' + repr({view_layer!r}))"""

_CAMERA_TEMPLATE = """_rman_cam = bpy.data.objects.get({camera!r})
if _rman_cam is not None:
    bpy.context.scene.camera = _rman_cam
else:
    print('RMAN_VARIANT_MISS camera=' + repr({camera!r}))"""

# ГЛОБАЛЬНЫЙ hide_render, а не per-слойный layer_collection.exclude: probe
# читает именно hide_render, и этот флаг действует одинаково на всех view
# layers — согласовано с семантикой "общий фильтр задачи" (см. спеку).
_COLLECTIONS_TEMPLATE = """for _rman_c in {collections!r}:
    _rman_col = bpy.data.collections.get(_rman_c['name'])
    if _rman_col is not None:
        _rman_col.hide_render = not _rman_c['render']
    else:
        print('RMAN_VARIANT_MISS collection=' + repr(_rman_c['name']))"""


def build_variant_pre(view_layer: str | None, camera: str | None,
                      collections_json: str | None) -> str:
    parts = []
    if view_layer:
        parts.append(_LAYER_TEMPLATE.format(view_layer=view_layer))
    if camera:
        parts.append(_CAMERA_TEMPLATE.format(camera=camera))
    collections = None
    if collections_json:
        try:
            collections = json.loads(collections_json)
        except (ValueError, TypeError):
            # битый JSON из БД — не вариантный сбой, а отсутствие данных:
            # молча пропускаем блок коллекций, не убивая весь пре-скрипт
            collections = None
    if collections:
        parts.append(_COLLECTIONS_TEMPLATE.format(collections=collections))
    if not parts:
        return ""
    # порядок: слой -> камера -> коллекции (fixed по брифу)
    body = textwrap.indent("\n".join(parts), "    ")
    # 'import bpy' здесь обязателен: композиция в _run_job ставит вариантную
    # часть ПЕРЕД render_script.build_pre_script(), который сам делает
    # 'import bpy' — без своего импорта первая же строка упала бы с NameError.
    # Внешний try/except — вариантный сбой (например, устаревшее имя объекта
    # после ручной правки .blend) не должен убивать весь рендер задачи.
    return (
        "import bpy\n"
        "try:\n"
        + body + "\n"
        "except Exception as _rman_e:\n"
        "    print('RMAN_VARIANT_ERROR ' + repr(_rman_e))\n"
    )
