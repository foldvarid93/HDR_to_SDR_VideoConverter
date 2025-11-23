<#
PowerShell build script to create a single-file Windows executable using PyInstaller.

Usage:
  .\build_exe.ps1           # builds with console (useful for debugging)
  .\build_exe.ps1 -NoConsole  # builds without console (GUI-only)

Notes:
- This installs/updates `pyinstaller` in the active Python environment using `pip`.
- The produced executable will be in the `dist\` folder named `HDR_to_SDR_VideoConverter.exe`.
- ffmpeg and HandBrakeCLI are not bundled and must be available on PATH at runtime.
#>
param(
    [switch]$NoConsole
)

# Find Python executable
$python = & python -c "import sys; print(sys.executable)" 2>$null
if (-not $?) {
    Write-Error "Python not found in PATH. Make sure python is available and try again."
    exit 1
}

Write-Host "Using Python:" $python

# Ensure pip is available
& "$python" -m pip install --upgrade pip | Out-Null

# Install pyinstaller if needed
Write-Host "Installing/Updating pyinstaller..."
& "$python" -m pip install --upgrade pyinstaller | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to install pyinstaller. Aborting."
    exit $LASTEXITCODE
}

# Build options
$script = "HandBrakeScript.py"
$distname = "HDR_to_SDR_VideoConverter"
$workpath = "build"
$specpath = "."
$extraArgs = @("--onefile", "--name", $distname, "--workpath", $workpath, "--specpath", $specpath)
if ($NoConsole) { $extraArgs += "--noconsole" }

# Run PyInstaller
Write-Host "Running PyInstaller..."
& "$python" -m PyInstaller @extraArgs $script
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}

Write-Host "Build finished. Executable is in the dist\ directory: dist\$distname.exe"
Write-Host "Reminder: ffmpeg and HandBrakeCLI must be available on PATH when running the executable."
try {
    $src = Join-Path -Path (Get-Location) -ChildPath "dist\$distname.exe"
    $dst = Join-Path -Path (Get-Location) -ChildPath "$distname.exe"
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination $dst -Force
        Write-Host "Copied exe to project root: $dst"
    }
    else {
        Write-Warning "Built exe not found at $src; cannot copy to root."
    }
} catch {
    Write-Warning "Failed to copy exe to root: $_"
}
