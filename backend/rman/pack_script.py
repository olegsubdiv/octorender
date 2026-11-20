"""Выполняется внутри blender -b <blend> --python pack_script.py -- <out>:
упаковывает внешние ресурсы в файл и сохраняет упакованную КОПИЮ по <out>
(copy=True — текущий сеанс Blender не переключается на неё)."""
import json
import sys

import bpy

out_path = sys.argv[sys.argv.index("--") + 1]
try:
    # линки-библиотеки: оператора может не быть в старых версиях, а без
    # линков он падает — в обоих случаях просто продолжаем с pack_all
    bpy.ops.file.pack_libraries()
except Exception:
    pass
bpy.ops.file.pack_all()
bpy.ops.wm.save_as_mainfile(filepath=out_path, compress=True, copy=True)
print("RMAN_PACK_BEGIN")
print(json.dumps({"ok": True}))
print("RMAN_PACK_END")
