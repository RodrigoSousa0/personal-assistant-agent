<#
.SYNOPSIS
    Installs John AI for your Windows account, then starts the setup.

.DESCRIPTION
    Run it from the folder you cloned:  scripts\install.ps1
    (If Windows refuses to run scripts:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1)

    It finds Python 3.12 (py -3.12, then python3.12; it offers to install it with winget for your
    user only) and hands over to src\pa\ops\install.py, which does the rest: a private environment
    under %LOCALAPPDATA%\JohnAI, the libraries from requirements\john.lock.txt checked against their
    hashes, a john.cmd on your user PATH, and then "john onboard".

    No administrator rights. Only your own profile and your own user PATH are written, never the
    machine PATH. Nothing is downloaded and run.

.PARAMETER NoOnboard
    Install only; do not start the setup afterwards.

.PARAMETER Branch
    The branch "john update" follows (default: main).

.PARAMETER WhatIf
    Print what would run and change nothing.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$NoOnboard,
    [string]$Branch = 'main'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Helper = Join-Path $Repo 'src\pa\ops\install.py'
$PythonFix = 'winget install -e --id Python.Python.3.12 --scope user --source winget'

function Find-Python312 {
    # The py launcher first, then python3.12 on the PATH. Returns the full path of a Python 3.12,
    # or $null. The interpreter itself reports its path, so the Microsoft Store stub (which exits
    # with an error and no version) is never taken for Python.
    # No double quote inside: Windows PowerShell 5.1 drops embedded double quotes from the
    # arguments it hands to a program. Exit code 1 (and no output) is "not Python 3.12".
    $probe = 'import sys; print(sys.executable) if sys.version_info[:2]==(3,12) else sys.exit(1)'
    $candidates = @(
        @{ Command = 'py'; Prefix = @('-3.12') },
        @{ Command = 'python3.12'; Prefix = @() }
    )
    foreach ($candidate in $candidates) {
        $found = Get-Command $candidate.Command -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        try {
            $reported = & $found.Source @($candidate.Prefix) -c $probe 2>$null
        }
        catch { continue }
        if ($LASTEXITCODE -eq 0 -and $reported) {
            $path = ([string]($reported | Select-Object -First 1)).Trim()
            if ($path) { return $path }
        }
    }
    return $null
}

# Python writes its path to a pipe in the ANSI code page and PowerShell 5.1 reads it as OEM, so
# an accented profile name is garbled (and some letters crash Python). Say UTF-8 on both sides.
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$Python = Find-Python312
if (-not $Python) {
    $Winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($Winget -and $WhatIfPreference) {
        # A dry run asks nothing and installs nothing.
        Write-Host "would run: $PythonFix"
    }
    elseif ($Winget) {
        $Answer = 'n'
        try {
            $Answer = Read-Host 'John AI needs Python 3.12 and it is not installed. Install it now with winget, for your user only? [Y/n]'
        }
        catch { $Answer = 'n' }
        # Without a console (a piped or scheduled run) Read-Host gives $null and raises nothing.
        # No answer is not a yes.
        if ($null -eq $Answer) { $Answer = 'n' }
        if (@('', 'y', 'yes') -contains $Answer.Trim().ToLowerInvariant()) {
            & $Winget.Source install -e --id Python.Python.3.12 --scope user --source winget
            $Python = Find-Python312
            if (-not $Python) {
                # The new install is not on this window's PATH yet; it is at its usual place.
                $Usual = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
                if (Test-Path -LiteralPath $Usual) { $Python = $Usual }
            }
        }
    }
    if (-not $Python) {
        Write-Host "John AI needs Python 3.12. Install it with: $PythonFix  then run scripts\install.ps1 again."
        exit 1
    }
}

$HelperArgs = @('-I', $Helper, 'install', '--repo', $Repo, '--branch', $Branch)
if ($NoOnboard) { $HelperArgs += '--no-onboard' }
if ($WhatIfPreference) { $HelperArgs += '--dry-run' }

& $Python @HelperArgs
exit $LASTEXITCODE
