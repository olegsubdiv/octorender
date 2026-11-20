$ErrorActionPreference = "Stop"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $env:Path = "C:\Program Files\nodejs;$env:Path"
}
Set-Location "$PSScriptRoot\frontend"
npm run build
if ($LASTEXITCODE -ne 0) { throw "npm run build failed (exit $LASTEXITCODE)" }
Set-Location "$PSScriptRoot\backend"
& .venv\Scripts\pyinstaller rman.spec --noconfirm --distpath ..\dist --workpath ..\build
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed (exit $LASTEXITCODE)" }
Write-Host "Done: dist\OctoRender\OctoRender.exe"
