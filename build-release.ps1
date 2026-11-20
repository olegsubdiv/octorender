$ErrorActionPreference = "Stop"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $env:Path = "C:\Program Files\nodejs;$env:Path"
}
Set-Location "$PSScriptRoot\frontend"
npm run build
if ($LASTEXITCODE -ne 0) { throw "npm run build failed (exit $LASTEXITCODE)" }
Set-Location "$PSScriptRoot\backend"
& .venv\Scripts\pyinstaller rman-onefile.spec --noconfirm --distpath ..\dist-release --workpath ..\build-release
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed (exit $LASTEXITCODE)" }
$exe = Get-Item "$PSScriptRoot\dist-release\OctoRender.exe"
Write-Host ("Done: {0} ({1:N1} MB)" -f $exe.FullName, ($exe.Length / 1MB))
