param(
    [ValidateSet('start', 'stop', 'status')]
    [string]$Action = 'start',
    [string]$PostgresBin = 'C:\Program Files\PostgreSQL\18\bin'
)

$ErrorActionPreference = 'Stop'
$cluster = Join-Path (Split-Path -Parent $PSScriptRoot) '.local\postgres'
$data = Join-Path $cluster 'data'
$pgCtl = Join-Path $PostgresBin 'pg_ctl.exe'
if (-not (Test-Path -LiteralPath (Join-Path $data 'PG_VERSION'))) {
    throw 'Project-local PostgreSQL data was not found. See README.md for setup.'
}

if ($Action -eq 'status') {
    & $pgCtl -D $data status
    exit $LASTEXITCODE
}
if ($Action -eq 'stop') {
    & $pgCtl -D $data -m fast -w -t 20 stop
    exit $LASTEXITCODE
}

$null = & $pgCtl -D $data status
if ($LASTEXITCODE -eq 0) { exit 0 }

$port = (Get-Content -LiteralPath (Join-Path $cluster 'port.txt') -Raw).Trim()
if ($port -notmatch '^\d{1,5}$' -or [int]$port -lt 1024 -or [int]$port -gt 65535) {
    throw 'Invalid port in .local/postgres/port.txt.'
}
$log = Join-Path $cluster 'server.log'
$arguments = "-D `"$data`" -l `"$log`" -o `"-h 127.0.0.1 -p $port`" -w -t 20 start"
$process = Start-Process -FilePath $pgCtl -ArgumentList $arguments -WindowStyle Hidden -PassThru
if (-not $process.WaitForExit(30000) -or $process.ExitCode -ne 0) {
    throw 'PostgreSQL did not start. Check .local/postgres/server.log.'
}
