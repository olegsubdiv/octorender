# -*- mode: python -*-
# РЕЛИЗНАЯ onefile-сборка (build-release.ps1): один OctoRender.exe без
# установки. Отличия от rman.spec: нет dev-инструмента fake_blender
# (внутренний, в релиз не едет) и нет COLLECT — всё пакуется в exe.
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["run_rman.py"],
    pathex=["."],
    datas=[
        ("../frontend/dist", "frontend_dist"),
        ("../assets/octorender-mini.png", "assets"),
        ("rman/probe_script.py", "rman"),
        ("../LICENSE", "licenses"),
        ("../frontend/src/assets/fonts/OFL.txt", "licenses"),
    ],
    hiddenimports=(collect_submodules("uvicorn") + ["pystray._win32"]),
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="OctoRender",
          console=False, icon="assets/octorender.ico",
          version="version_info.py")
