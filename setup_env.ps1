param(
    [switch]$CN,
    [switch]$Headless
)

$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

Write-Host "=== PWR_SIM_YS One-Click Python Environment Setup (Windows 11 x64) ==="

function Find-Python310 {
    foreach ($cand in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"), @("python"))) {
        try {
            $exe = $cand[0]
            $extra = if ($cand.Length -gt 1) { $cand[1..($cand.Length - 1)] } else { @() }
            & $exe @extra -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return ,$cand
            }
        } catch {}
    }
    return $null
}

$PyCmd = Find-Python310
if (-not $PyCmd) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "[0/4] Python >= 3.10 not found; installing Python 3.12 via winget ..."
        winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $PyCmd = Find-Python310
    }
}

if (-not $PyCmd) {
    Write-Error "Python >= 3.10 is required. Install Python 3.12 (x64) from python.org or run 'winget install Python.Python.3.12' and re-run .\setup_env.ps1."
    exit 1
}

$PyExe = $PyCmd[0]
$PyArgs = if ($PyCmd.Length -gt 1) { $PyCmd[1..($PyCmd.Length - 1)] } else { @() }
$PyVer = & $PyExe @PyArgs --version
Write-Host "[1/4] Using Python: $PyVer"

if (-not (Test-Path ".venv")) {
    Write-Host "[2/4] Creating virtual environment at .venv ..."
    & $PyExe @PyArgs -m venv .venv
} else {
    Write-Host "[2/4] Reusing existing .venv"
}

$PipArgs = @()
if ($CN) {
    $PipArgs = @("-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--trusted-host", "pypi.tuna.tsinghua.edu.cn")
    Write-Host "[3/4] Installing Python dependencies (Tsinghua PyPI mirror) & editable sim-ys package ..."
} else {
    Write-Host "[3/4] Installing Python dependencies & editable sim-ys package ..."
}

& ".venv\Scripts\python.exe" -m pip install @PipArgs --upgrade pip setuptools wheel | Out-Null
if ($Headless) {
    Write-Host "      (-Headless: skipping PySide6-Essentials/pyqtgraph GUI packages)"
    & ".venv\Scripts\python.exe" -m pip install @PipArgs "numpy>=1.24" "scipy>=1.11" "jsonschema>=4.18" "pycparser>=2.21"
} else {
    & ".venv\Scripts\python.exe" -m pip install @PipArgs -r requirements.txt
}
& ".venv\Scripts\python.exe" -m pip install --no-build-isolation --no-deps -e .

Write-Host "[4/4] Verifying Python stack & Windows x64 core binary (lib\sim_ys_core.dll) ..."
if ($Headless) {
    & ".venv\Scripts\python.exe" -c "import importlib.metadata as m, numpy, scipy, jsonschema, pycparser; print('Python headless stack OK: numpy', numpy.__version__, '| scipy', scipy.__version__, '| jsonschema', m.version('jsonschema'))"
} else {
    & ".venv\Scripts\python.exe" -c "import importlib.metadata as m, numpy, pyqtgraph, PySide6, jsonschema, pycparser; print('Python stack OK: numpy', numpy.__version__, '| PySide6', PySide6.__version__, '| jsonschema', m.version('jsonschema'))"
}

if (Test-Path "lib\sim_ys_core.dll") {
    & ".venv\Scripts\sim-ys.exe" info
    if (Test-Path "bin\buck_vmc_sim.exe") {
        & ".\bin\buck_vmc_sim.exe" --mode closed-loop
    }
    Write-Host ""
    Write-Host "Setup complete! Next steps:"
    Write-Host "  .venv\Scripts\sim-ys.exe preflight"
    Write-Host "  .venv\Scripts\sim-ys.exe mcp doctor"
    Write-Host "  .venv\Scripts\sim-ys.exe mcp config --client all"
    Write-Host "  .venv\Scripts\sim-ys.exe demo list"
    Write-Host "  .venv\Scripts\sim-ys-scope.exe <file.wfs>"
} else {
    Write-Warning "lib\sim_ys_core.dll is not bundled in git source checkout yet."
    Write-Host "Download the Windows x64 release zip (PWR_SIM_YS_windows_x64.zip) from:"
    Write-Host "  https://github.com/yangshuai2022-star/PWR_SIM_YS/releases"
    Write-Host "and extract lib\sim_ys_core.dll, lib\sim_ys_core.lib, and bin\*.exe into this folder."
}
