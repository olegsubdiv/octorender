import json

import bpy


def _scene_compositor_info(scene):
    """(file_outputs, composite_linked) для сцены.

    Task 8: файлы, которые пишут ноды File Output композитора, воркер не
    забирает — их нужно честно детектировать, чтобы задача осталась локальной
    (см. _analyze_job). Отдельно: если основной выход композитора никуда не
    подключён (весь реальный вывод идёт через File Output), skip-existing
    опасен — render.filepath получает по use_placeholder только пустышки.

    ВАЖНО: API компоузера сцены в Blender 5.x отличается от 4.x (проверено
    экспериментом на фактически установленном Blender 5.1.2 — см.
    task-8-report.md): дерево композитинга сцены — это scene.compositing_node_group
    (тип CompositorNodeTree), а не scene.node_tree; ноды Composite в 5.x не
    существует — её роль выполняет NodeGroupOutput (node.type == 'GROUP_OUTPUT'),
    чьи входные сокеты (кроме служебного NodeSocketVirtual — "растущий" слот для
    новых сокетов) соответствуют выходам интерфейса дерева. Нода File Output
    (CompositorNodeOutputFile, node.type == 'OUTPUT_FILE') хранит каталог в
    атрибуте `directory` в 5.x (в 4.x — `base_path`; читаем оба через getattr,
    без ветвления по версии).

    При отсутствии композитора у сцены (compositing_node_group is None — в
    т.ч. при "use_nodes=True" из фабричного стартапа: дерево создаётся лениво
    и до первого захода в редактор компоузера остаётся None) — ([], True),
    чтобы обычные сцены не попадали под ограничение. На Blender 4.x (и любой
    другой версии, где самого RNA-свойства compositing_node_group не
    существует) — тот же безопасный дефолт: `getattr` с default=None не
    роняет анализ.

    Вся функция дополнительно обёрнута в try/except (см. ниже) — анализ ЛЮБОГО
    файла не должен падать из-за непредвиденного сдвига API компоузера в
    неучтённой версии Blender; в худшем случае просто теряем сигнал File
    Output/composite_linked для этой сцены, а не всю пробу целиком.
    """
    try:
        return _scene_compositor_info_unsafe(scene)
    except Exception:
        return [], True


def _scene_compositor_info_unsafe(scene):
    file_outputs = []
    node_group = getattr(scene, "compositing_node_group", None)
    if node_group is None:
        return file_outputs, True
    group_outputs = []
    for node in node_group.nodes:
        if node.type == "OUTPUT_FILE":
            file_outputs.append(
                getattr(node, "directory", None) or getattr(node, "base_path", ""))
        elif node.type == "GROUP_OUTPUT":
            group_outputs.append(node)
    if not group_outputs:
        # нет явной ноды-выхода дерева — не найдено надёжного способа судить
        # о подключении, безопасный дефолт "подключён" (см. бриф, "развилка")
        return file_outputs, True
    composite_linked = any(
        inp.is_linked for node in group_outputs for inp in node.inputs
        if inp.bl_idname != "NodeSocketVirtual")
    return file_outputs, composite_linked


def _scene_collections(children):
    """Плоский список коллекций поддерева (рекурсивно, глубина не
    ограничена) — вспомогательная для _scene_variant_info.

    Сама master collection сцены (s.collection) сюда не передаётся — только
    её children, как в аутлайнере Blender, где master collection не
    отображается отдельным элементом дерева. Имена коллекций уникальны в
    пределах bpy.data, так что плоского списка достаточно: конструктор
    вариантов задачи ищет по имени.
    """
    result = []
    for c in children:
        result.append({"name": c.name, "render": not c.hide_render})
        result.extend(_scene_collections(c.children))
    return result


def _scene_variant_info(s):
    """(view_layers, cameras, collections) для сцены.

    Task 1 этапа B: конструктор вариантов задачи (окно job-а) предлагает
    пользователю выбрать слой/камеру/набор коллекций для рендера — эти данные
    читаются из scenes_json пробы (см. дизайн Stage B, "Probe v2").

    Как и _scene_compositor_info, вся функция обёрнута в try/except: анализ
    ЛЮБОГО файла не должен падать из-за сдвига API (view_layers/objects/
    collection) в неучтённой версии Blender — в худшем случае конструктор
    вариантов просто не получит данные по этой сцене (безопасный дефолт —
    пустые списки по всем трём ключам), а не уронит всю пробу целиком.
    """
    try:
        return _scene_variant_info_unsafe(s)
    except Exception:
        return [], [], []


def _scene_variant_info_unsafe(s):
    view_layers = [{"name": vl.name, "use": vl.use} for vl in s.view_layers]
    cameras = [o.name for o in s.objects if o.type == "CAMERA"]
    collections = _scene_collections(s.collection.children)
    return view_layers, cameras, collections


def _scene_dict(s):
    file_outputs, composite_linked = _scene_compositor_info(s)
    view_layers, cameras, collections = _scene_variant_info(s)
    return {
        "name": s.name,
        "frame_start": s.frame_start,
        "frame_end": s.frame_end,
        "camera": s.camera.name if s.camera else None,
        "engine": s.render.engine,
        "output_path": s.render.filepath,
        "file_format": s.render.image_settings.file_format,
        "file_outputs": file_outputs,
        "composite_linked": composite_linked,
        "view_layers": view_layers,
        "cameras": cameras,
        "collections": collections,
    }


if __name__ == "__main__":
    # только под реальным Blender (--python эту же точку входа исполняет с
    # __name__ == "__main__" — проверено экспериментом на Blender 5.1.2):
    # unit-тесты (test_probe_script.py) импортируют модуль напрямую (с
    # заглушкой sys.modules["bpy"]) ради чистых функций выше и не должны
    # тянуть настоящий bpy.data/bpy.context.
    data = {
        "file_version": ".".join(str(x) for x in bpy.data.version),
        "active_scene": bpy.context.scene.name,
        "scenes": [_scene_dict(s) for s in bpy.data.scenes],
        "deps": [str(p) for p in bpy.utils.blend_paths(
            absolute=False, packed=False, local=False)],
    }
    print("RMAN_PROBE_BEGIN")
    print(json.dumps(data))
    print("RMAN_PROBE_END")
