$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

Write-Host "=== PWR_SIM_YS Environment Setup (Windows 11 x64) ==="

$PyCmd = $null
foreach ($cand in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"), @("python"))) {
    try {
        $exe = $cand[0]
        $extra = if ($cand.Length -gt 1) { $cand[1..($cand.Length - 1)] } else { @() }
        & $exe @extra -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PyCmd = $cand
            break
        }
    } catch {}
}

if (-not $PyCmd) {
    Write-Error "Python >= 3.10 is required. Install Python 3.12 (x64) from python.org or 'winget install Python.Python.3.12' and re-run."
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

Write-Host "[3/4] Installing Python dependencies (numpy, scipy, PySide6, pyqtgraph) ..."
& ".venv\Scripts\python.exe" -m pip install --upgrade pip | Out-Null
& ".venv\Scripts\python.exe" -m pip install -r requirements.txt

Write-Host "[4/4] Checking Windows x64 core binary (lib\sim_ys_core.dll) ..."
if (Test-Path "lib\sim_ys_core.dll") {
    $env:PYTHONPATH = "$RootDir\python;$RootDir\scope"
    & ".venv\Scripts\python.exe" -c "import sim_ys; print(f'sim_ys ctypes ABI v{sim_ys.abi_version()} (core {sim_ys.version_string()}) OK')"
    if (Test-Path "bin\buck_vmc_sim.exe") {
        & ".\bin\buck_vmc_sim.exe" --mode closed-loop
    }
    Write-Host ""
    Write-Host "Setup complete! Next steps:"
    Write-Host "  Copy-Item -Recurse user_config\template_step_by_step user_config\projects\my_buck"
    Write-Host "  .venv\Scripts\python.exe user_config\projects\my_buck\04_run_sim.py --mode closed-loop"
} else {
    Write-Warning "lib\sim_ys_core.dll is not bundled in git source checkout yet."
    Write-Host "Download the Windows x64 release zip (PWR_SIM_YS_windows_x64.zip) from:"
    Write-Host "  https://github.com/yangshuai2022-star/PWR_SIM_YS/releases"
    Write-Host "and extract lib\sim_ys_core.dll, lib\sim_ys_core.lib, and bin\*.exe into this folder."
}
