<p align="center"><img src="octorender.png" width="128" alt="OctoRender" /></p>

# OctoRender

Free render farm manager for Blender on a Windows LAN. Drop a .blend on
one PC — every machine on your network picks up frames and renders them
in parallel. No server, no accounts, no setup beyond running the app.

## Features

- Job queue with drag-and-drop ordering and live progress
- Automatic node discovery on the local network — zero configuration
- Frame-level distribution: all online nodes share one job
- Finished frames are collected on the PC that owns the job
- Scene / view layer / camera variants: one .blend → a batch of jobs
- Frame previews right in the queue, including EXR
- Per-job "local render only" mode and a global offline mode
- Tray control: pause / resume rendering in one click

## Requirements

- Windows 10/11 x64
- [Blender](https://www.blender.org/) 4.x or 5.x on every render node
- Microsoft Edge WebView2 Runtime (preinstalled on most systems)

## Getting started

1. Download `OctoRender.exe` from
   [Releases](https://github.com/olegsubdiv/octorender/releases) — a
   single portable file, no installation.
2. Run it on every PC that should render. Allow it through Windows
   Firewall (it uses TCP 8720 and UDP 8722 on the local network).
3. Add a .blend file — the farm does the rest.

> **Windows SmartScreen note:** the binary is not code-signed (it is a
> free app). If SmartScreen warns you, choose **More info → Run anyway**.

App data is stored in `%LOCALAPPDATA%\RenderManager`.

## License

OctoRender is free software distributed in binary form; the source code
is not published. Provided as is, without warranty of any kind.
