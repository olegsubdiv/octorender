"""Юнит-тесты чистой функции _scene_compositor_info из probe_script.py —
без реального Blender: sys.modules["bpy"] подменяется пустой заглушкой перед
импортом (нужна только чтобы `import bpy` в probe_script.py не упал), а сама
функция тестируется на фейковых объектах сцены/дерева/нод.

probe_script.py собирает эффектный код (сбор data + print) под
`if __name__ == "__main__":` — при импорте модуля (как здесь, __name__ ==
"rman.probe_script") этот блок не исполняется, так что настоящие
bpy.data/bpy.context не нужны вовсе.
"""
import sys
import types

if "bpy" not in sys.modules:
    sys.modules["bpy"] = types.ModuleType("bpy")

from rman import probe_script  # noqa: E402 (после подмены sys.modules)


class FakeSocket:
    def __init__(self, bl_idname="NodeSocketColor", is_linked=False):
        self.bl_idname = bl_idname
        self.is_linked = is_linked


class FakeNode:
    def __init__(self, node_type, directory=None, inputs=None):
        self.type = node_type
        if directory is not None:
            self.directory = directory
        self.inputs = inputs or []


class OldStyleFileOutputNode:
    """Имитация Blender 4.x: у File Output ноды нет `directory`, только
    `base_path` (см. task-8-report.md, находка Critical)."""
    type = "OUTPUT_FILE"
    base_path = "//legacy_passes/"
    inputs = []


class FakeNodeGroup:
    def __init__(self, nodes):
        self.nodes = nodes


class FakeScene:
    _MISSING = object()

    def __init__(self, compositing_node_group=_MISSING):
        # сентинел _MISSING — атрибута нет вовсе (не просто None), имитирует
        # Blender 4.x, где самого RNA-свойства compositing_node_group не
        # существует
        if compositing_node_group is not self._MISSING:
            self.compositing_node_group = compositing_node_group


def test_no_compositing_node_group_attribute_at_all():
    # Blender 4.x: атрибута нет вовсе — не должно кидать AttributeError наружу
    scene = FakeScene()
    assert probe_script._scene_compositor_info(scene) == ([], True)


def test_compositing_node_group_none():
    # фабричный дефолт use_nodes=True без захода в редактор компоузера
    scene = FakeScene(compositing_node_group=None)
    assert probe_script._scene_compositor_info(scene) == ([], True)


def test_file_output_node_with_linked_group_output():
    fo = FakeNode("OUTPUT_FILE", directory="//passes/")
    go = FakeNode("GROUP_OUTPUT", inputs=[FakeSocket(is_linked=True)])
    scene = FakeScene(FakeNodeGroup([fo, go]))
    file_outputs, composite_linked = probe_script._scene_compositor_info(scene)
    assert file_outputs == ["//passes/"]
    assert composite_linked is True


def test_file_output_node_with_unlinked_group_output():
    fo = FakeNode("OUTPUT_FILE", directory="//passes/")
    go = FakeNode("GROUP_OUTPUT", inputs=[FakeSocket(is_linked=False)])
    scene = FakeScene(FakeNodeGroup([fo, go]))
    file_outputs, composite_linked = probe_script._scene_compositor_info(scene)
    assert file_outputs == ["//passes/"]
    assert composite_linked is False


def test_virtual_socket_ignored_when_real_socket_linked():
    # виртуальный "растущий" сокет группы игнорируется — считает только
    # реальный (не NodeSocketVirtual) вход
    go = FakeNode("GROUP_OUTPUT", inputs=[
        FakeSocket(bl_idname="NodeSocketColor", is_linked=True),
        FakeSocket(bl_idname="NodeSocketVirtual", is_linked=False),
    ])
    scene = FakeScene(FakeNodeGroup([go]))
    _, composite_linked = probe_script._scene_compositor_info(scene)
    assert composite_linked is True


def test_virtual_socket_linked_does_not_count():
    # даже если бы виртуальный сокет каким-то образом оказался is_linked —
    # он не должен давать composite_linked=True сам по себе
    go = FakeNode("GROUP_OUTPUT", inputs=[
        FakeSocket(bl_idname="NodeSocketVirtual", is_linked=True),
    ])
    scene = FakeScene(FakeNodeGroup([go]))
    _, composite_linked = probe_script._scene_compositor_info(scene)
    assert composite_linked is False


def test_no_group_output_node_defaults_to_linked():
    # File Output есть, но явной ноды-выхода дерева не нашли — безопасный
    # дефолт "подключён" (см. бриф, "развилка")
    fo = FakeNode("OUTPUT_FILE", directory="//passes/")
    scene = FakeScene(FakeNodeGroup([fo]))
    file_outputs, composite_linked = probe_script._scene_compositor_info(scene)
    assert file_outputs == ["//passes/"]
    assert composite_linked is True


def test_base_path_fallback_for_old_style_node():
    # Blender 4.x-стиль ноды (нет `directory`, есть `base_path`)
    scene = FakeScene(FakeNodeGroup([OldStyleFileOutputNode()]))
    file_outputs, _ = probe_script._scene_compositor_info(scene)
    assert file_outputs == ["//legacy_passes/"]


def test_no_compositor_nodes_at_all():
    scene = FakeScene(FakeNodeGroup([]))
    assert probe_script._scene_compositor_info(scene) == ([], True)


def test_unexpected_exception_degrades_silently():
    # непредвиденный сдвиг API (другая версия Blender) — не роняет пробу
    # ВСЕГО файла, только тихо теряет сигнал для этой сцены
    class BoomNodeGroup:
        @property
        def nodes(self):
            raise RuntimeError("непредвиденный сдвиг API")

    scene = FakeScene(BoomNodeGroup())
    assert probe_script._scene_compositor_info(scene) == ([], True)


def test_exception_mid_iteration_discards_partial_file_outputs():
    # исключение на середине обхода нод не должно оставить частично
    # заполненный file_outputs — деградация обязана быть полной ([], True)
    class BoomOnSecondAccessNode:
        _reads = {"n": 0}

        def __init__(self):
            pass

        @property
        def type(self):
            BoomOnSecondAccessNode._reads["n"] += 1
            if BoomOnSecondAccessNode._reads["n"] > 1:
                raise RuntimeError("boom")
            return "OUTPUT_FILE"

        directory = "//passes/"

    scene = FakeScene(FakeNodeGroup(
        [BoomOnSecondAccessNode(), BoomOnSecondAccessNode()]))
    assert probe_script._scene_compositor_info(scene) == ([], True)


# --- _scene_variant_info (Stage B, Probe v2: слои/камеры/коллекции) -------

class FakeViewLayer:
    def __init__(self, name, use=True):
        self.name = name
        self.use = use


class FakeObject:
    def __init__(self, name, obj_type="MESH"):
        self.name = name
        self.type = obj_type


class FakeCollection:
    def __init__(self, name, hide_render=False, children=None):
        self.name = name
        self.hide_render = hide_render
        self.children = children or []


class FakeMasterCollection:
    """s.collection сцены — сама master collection не попадает в вывод
    (как в аутлайнере Blender), только её children."""

    def __init__(self, children=None):
        self.children = children or []


class FakeVariantScene:
    def __init__(self, view_layers=None, objects=None, collection=None):
        self.view_layers = [] if view_layers is None else view_layers
        self.objects = [] if objects is None else objects
        self.collection = collection or FakeMasterCollection()


def test_scene_variant_info_layers_cameras_nested_collections():
    view_layers = [
        FakeViewLayer("ViewLayer", use=True),
        FakeViewLayer("Extra", use=False),
    ]
    objects = [
        FakeObject("Camera", "CAMERA"),
        FakeObject("Cube", "MESH"),
        FakeObject("Camera.001", "CAMERA"),
        FakeObject("Light", "LIGHT"),
    ]
    # дерево глубины 2: A -> A1 (оба render), B (hide_render=True, без детей)
    coll_a1 = FakeCollection("A1")
    coll_a = FakeCollection("A", children=[coll_a1])
    coll_b = FakeCollection("B", hide_render=True)
    collection = FakeMasterCollection(children=[coll_a, coll_b])

    scene = FakeVariantScene(
        view_layers=view_layers, objects=objects, collection=collection)

    layers, cameras, collections = probe_script._scene_variant_info(scene)

    assert layers == [
        {"name": "ViewLayer", "use": True},
        {"name": "Extra", "use": False},
    ]
    assert cameras == ["Camera", "Camera.001"]
    assert collections == [
        {"name": "A", "render": True},
        {"name": "A1", "render": True},
        {"name": "B", "render": False},
    ]


def test_scene_variant_info_unexpected_exception_degrades_all_three():
    # непредвиденный сдвиг API (другая версия Blender) — не роняет пробу
    # ВСЕГО файла, только тихо теряет сигнал для этой сцены (все три ключа)
    class BoomVariantScene:
        @property
        def view_layers(self):
            raise RuntimeError("непредвиденный сдвиг API")

        objects = []
        collection = FakeMasterCollection()

    scene = BoomVariantScene()
    assert probe_script._scene_variant_info(scene) == ([], [], [])
