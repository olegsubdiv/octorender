<p align="center"><img src="octorender.png" width="128" alt="OctoRender" /></p>

# OctoRender

OctoRender is an open source render farm manager for Blender on a Windows LAN.
Add a Blender scene on one PC to distribute its frames across the farm.

## Features

- Job queue with drag-and-drop ordering and live progress
- Automatic node discovery on the local network
- Frame-level distribution: all online nodes share one job
- Finished frames are collected on the PC that owns the job
- Per-PC Cycles device selection for CPU and GPU rendering
- Scene / view layer / camera variants: one .blend → a batch of jobs
- Frame previews right in the queue, including EXR
- Per-job "local render only" mode and a global offline mode
- Tray control: pause / resume rendering in one click

## Requirements

- Windows 10/11 x64
- [Blender](https://www.blender.org/) 4.x or 5.x on every render node
- Microsoft Edge WebView2 Runtime (preinstalled on most systems)

## Getting started

1. Download the portable `OctoRender.exe` from [Releases](https://github.com/olegsubdiv/octorender/releases).
2. Run it on every PC that should render. Allow it through Windows
   Firewall (it uses TCP 8720 and UDP 8722 on the local network).
3. Set the same non-empty farm code in Settings on all participating PCs.
4. Add a `.blend` file and enable rendering on the PCs you want to use.

App data is stored in `%LOCALAPPDATA%\RenderManager`.

Use the farm on a trusted private LAN. The farm code authenticates messages
between nodes. Network traffic is not encrypted. Avoid port forwarding.
Settings includes a GitHub update check and a button to install new versions.

## Build from source

Use Windows x64 with Python 3.14 and Node.js 24. Build scripts expect the
Python environment at `backend\.venv`. Run these commands from the repository root.

```powershell
py -3.14 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt -c backend\constraints-win-py314.txt
npm ci --prefix frontend
.\build-release.ps1
```

The portable build is written to `dist-release\OctoRender.exe`. To run
from source, build the frontend first and launch the Python entry point.

```powershell
npm run build --prefix frontend
backend\.venv\Scripts\python.exe backend\run_rman.py
```

Run the frontend checks with `npm run check --prefix frontend` and
`npm test --prefix frontend`. For the backend, run `.venv\Scripts\python.exe
-m pytest -q` from the `backend` directory.

Each release from v0.9.11-beta links to the source used for its Windows
binary and includes third-party notices.

To rebuild OctoRender with a modified pystray library, set up the build
environment above, install your modified pystray source into
`backend\.venv` with `python -m pip install --no-deps --force-reinstall`
and run `build-release.ps1` again. The release includes the original
pystray source and its license.

## Report a problem

Open a [GitHub issue](https://github.com/olegsubdiv/octorender/issues) with your
OctoRender and Blender versions and a short description. Remove private
project paths, machine details, credentials and personal data from attachments.

## License

OctoRender is licensed under the GNU General Public License, version 3
(GPL-3.0-only). If you distribute a modified version, recipients must be able
to obtain its corresponding source under GPLv3. See [LICENSE](LICENSE).

Golos Text is distributed under the [SIL Open Font License 1.1](frontend/src/assets/fonts/OFL.txt).
Third-party dependencies retain their respective licenses.
