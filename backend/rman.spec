# -*- mode: python -*-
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
        ("rman/dev/fake_blender.py", "rman/dev"),
    ],
    hiddenimports=(collect_submodules("uvicorn") + ["pystray._win32"]),
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="OctoRender",
          console=False, icon="assets/octorender.ico",
          version="version_info.py")
coll = COLLECT(exe, a.binaries, a.datas, name="OctoRender")
