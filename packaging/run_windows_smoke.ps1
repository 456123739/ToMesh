# Run the copied native executable with Windows system paths only. This script
# never starts Python and never accepts a backend-only result as GUI evidence.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [Parameter(Mandatory = $true)][string]$Root,
    [int]$TimeoutSeconds = 210
)
$ErrorActionPreference = 'Stop'
$exePath = (Resolve-Path -LiteralPath $Executable).Path
$rootPath = (Resolve-Path -LiteralPath $Root).Path
if ([IO.Path]::GetDirectoryName($exePath) -ne $rootPath) {
    throw 'Copy the executable beside the synthetic pack before this test.'
}
$systemPaths = @(
    "$env:SystemRoot\System32",
    "$env:SystemRoot",
    "$env:SystemRoot\System32\Wbem",
    "$env:SystemRoot\System32\WindowsPowerShell\v1.0"
)
$savedPath = $env:PATH
$isolatedVariables = @('PYTHONHOME', 'PYTHONPATH', 'VIRTUAL_ENV', 'CONDA_PREFIX', 'TCL_LIBRARY', 'TK_LIBRARY')
$savedVariables = @{}
foreach ($name in $isolatedVariables) {
    $savedVariables[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
$process = $null
try {
    $env:PATH = $systemPaths -join ';'
    foreach ($name in $isolatedVariables) {
        [Environment]::SetEnvironmentVariable($name, $null, 'Process')
    }
    # CreateProcess receives this reduced environment, including no venv paths.
    $env:TOMESH_SMOKE_SYSTEM_PATH = '1'
    $arguments = '--smoke-test "' + $rootPath + '"'
    $process = Start-Process -FilePath $exePath -ArgumentList $arguments -WorkingDirectory $rootPath -PassThru
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        Stop-Process -Id $process.Id -Force
        throw "GUI smoke exceeded $TimeoutSeconds seconds."
    }
    $process.Refresh()
    if ($process.ExitCode -ne 0) {
        throw "Native GUI exited with code $($process.ExitCode). Inspect smoke-output artifacts."
    }
    $resultPath = Join-Path $rootPath 'smoke-output\smoke-result.json'
    if (-not (Test-Path -LiteralPath $resultPath)) { throw 'No GUI smoke evidence was written.' }
    $evidence = Get-Content -LiteralPath $resultPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $evidence.ok -or -not $evidence.frozen -or $evidence.platform -ne 'win32') {
        throw 'Result does not prove a successful native Windows executable run.'
    }
    if ($evidence.mode -ne 'real-tk-mainloop' -or -not $evidence.final_gui.window_viewable) {
        throw 'No real, visible Tk window was recorded.'
    }
    if (-not $evidence.selection_checked -or -not ($evidence.source_archived -or $evidence.source_trashed)) {
        throw 'Selection/source-install checks were not performed.'
    }
    if (-not $evidence.whole_pack_default) {
        throw 'The default one-click whole-pack conversion path was not exercised.'
    }
    if (-not $evidence.conversion.installation) {
        throw 'Conversion was not installed into the tacz folder.'
    }
    $installedZip = [string]$evidence.conversion.installation.installed_zip
    if (-not (Test-Path -LiteralPath $installedZip)) {
        throw "Installed mesh pack missing: $installedZip"
    }
    if ([IO.Path]::GetDirectoryName((Resolve-Path -LiteralPath $installedZip).Path) -ne $rootPath) {
        throw 'Installed mesh pack is not beside the executable.'
    }
    $blocked = @($evidence.inspection.guns | Where-Object { $_.verdict -eq 'BLOCKED' })
    if ($blocked.Count -lt 1 -or $evidence.conversion.converted_guns -lt 1) {
        throw 'Mixed healthy/blocked fixture did not exercise partial conversion.'
    }
    foreach ($row in $evidence.final_gui.tree_rows) {
        if ($row.values[6] -eq 'BLOCKED' -and $row.checked) { throw 'Blocked gun was selected.' }
    }
    if ($evidence.environment_path -ne ($systemPaths -join ';')) {
        throw 'Executable was not run under the expected Windows-only PATH.'
    }
    foreach ($name in @('gui-audited.png', 'gui-final.png')) {
        $screenshot = Join-Path $rootPath "smoke-output\$name"
        if (-not (Test-Path -LiteralPath $screenshot) -or (Get-Item -LiteralPath $screenshot).Length -lt 1000) {
            throw "Missing or empty real GUI screenshot: $name"
        }
    }
    [ordered]@{
        executable = $exePath
        exit_code = $process.ExitCode
        windows_system_path_only = $true
        path = $env:PATH
        python_variables_removed = $isolatedVariables
        real_tk_window = $true
        timestamp_utc = [DateTime]::UtcNow.ToString('o')
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $rootPath 'smoke-output\launcher.json') -Encoding UTF8
    Write-Host 'Native Windows GUI smoke passed with Windows system paths only.'
}
finally {
    $env:PATH = $savedPath
    foreach ($name in $isolatedVariables) {
        [Environment]::SetEnvironmentVariable($name, $savedVariables[$name], 'Process')
    }
    Remove-Item Env:TOMESH_SMOKE_SYSTEM_PATH -ErrorAction SilentlyContinue
}
