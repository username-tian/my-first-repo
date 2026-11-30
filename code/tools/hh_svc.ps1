# hanhai service launcher (dev machine, Windows PowerShell 5.1; ASCII-only on purpose:
# PS 5.1 misreads BOM-less UTF-8 comments).
#
# Why this exists (2026-11-23 incident): anything started from an agent shell command
# tree (incl. Start-Process) is killed when that command / turn is interrupted. That
# took down PostgreSQL (postmaster + all backends, unclean) and the backend daemon.
# Daemon-class processes are therefore created through WMI (parent = WmiPrvSE, own
# hidden console), detached from the caller. See guardrails.md "Service restart".
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File code\tools\hh_svc.ps1 -Role status
#   ... -Role backend    # idempotent restart: kill ALL run_server/uvicorn instances, launch ONE
#   ... -Role pg         # start PostgreSQL if no postmaster is alive (cleans orphan children)
param([Parameter(Mandatory = $true)][ValidateSet("status", "backend", "pg")][string]$Role)
$ErrorActionPreference = "Stop"

$PgBin = "E:\hanhai\tools\pgsql\bin"
$PgData = "E:\hanhai\tools\pgsql\data"
$ServerDir = "E:\hanhai\code\server"

function Show($p) {
    $par = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $p.ParentProcessId) -ErrorAction SilentlyContinue
    $cmd = [string]$p.CommandLine
    if ($cmd.Length -gt 110) { $cmd = $cmd.Substring(0, 110) }
    Write-Output ("  pid=" + $p.ProcessId + " started=" + $p.CreationDate + " parent=" + $p.ParentProcessId +
                  "(" + $(if ($par) { $par.Name } else { "dead" }) + ") " + $p.Name + " :: " + $cmd)
}

function Launch([string]$CmdLine, [string]$WorkDir) {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $CmdLine; CurrentDirectory = $WorkDir; ProcessStartupInformation = $startup
    }
    if ($r.ReturnValue -ne 0) { throw ("WMI Create failed, ReturnValue=" + $r.ReturnValue) }
    Write-Output ("  launched (WMI) :: " + $CmdLine)
}

function Get-Backend {
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match "^python" -and $_.CommandLine -match "run_server\.py|hanhai_server\.main" })
}

function Get-PgAll { @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "postgres.exe" }) }

function Test-PgReady {
    # postmaster alive + pid file says ready
    $pidFile = Join-Path $PgData "postmaster.pid"
    if (-not (Test-Path $pidFile)) { return $false }
    $lines = Get-Content $pidFile -ErrorAction SilentlyContinue
    if (-not $lines -or $lines.Count -lt 8) { return $false }
    $pm = [int]$lines[0]
    return [bool](Get-Process -Id $pm -ErrorAction SilentlyContinue) -and ($lines[7].Trim() -eq "ready")
}

switch ($Role) {
    "status" {
        Write-Output "[postgres]"
        $pg = Get-PgAll
        if ($pg.Count -eq 0) { Write-Output "  (none)" } else { $pg | ForEach-Object { Show $_ } }
        Write-Output ("  ready: " + (Test-PgReady))
        Write-Output "[hanhai backend]"
        $be = Get-Backend
        if ($be.Count -eq 0) { Write-Output "  (none)" } else { $be | ForEach-Object { Show $_ } }
        try {
            $v = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 5).info.version
            Write-Output ("  http :8000 ok, version " + $v)
        } catch { Write-Output "  http :8000 not responding" }
    }
    "backend" {
        # 1) kill EVERY instance (stray daemons crash-loop on port 8000 and flood the log)
        $old = Get-Backend
        foreach ($p in $old) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
        if ($old.Count -gt 0) {
            Start-Sleep -Seconds 2
            $left = Get-Backend
            if ($left.Count -gt 0) { throw ("backend processes still alive after kill: " + ($left.ProcessId -join ",")) }
            Write-Output ("  stopped " + $old.Count + " process(es)")
        }
        # 2) launch exactly one daemon, UTF-8 mode (WMI children do not inherit the shell env,
        #    so -X utf8 must be explicit: otherwise open() defaults to the ANSI code page)
        $py = (Get-Command python).Source
        Launch ('"' + $py + '" -X utf8 "' + (Join-Path $ServerDir "run_server.py") + '"') $ServerDir
        # 3) wait for :8000
        $v = $null
        for ($i = 0; $i -lt 20; $i++) {
            Start-Sleep -Seconds 2
            try { $v = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 3).info.version; break } catch { }
        }
        if (-not $v) { throw "backend did not come up on :8000 within 40s (check uvicorn.out.log)" }
        Write-Output ("  backend up, version " + $v + ", instances: " + (Get-Backend).Count)
    }
    "pg" {
        # postmaster = postgres.exe without --fork; children carry --fork/--forkaux/--forkbgworker
        $all = Get-PgAll
        $pm = @($all | Where-Object { ([string]$_.CommandLine) -notmatch "--fork" })
        $kids = @($all | Where-Object { ([string]$_.CommandLine) -match "--fork" })
        $pmIds = @($pm | ForEach-Object { $_.ProcessId })
        # orphan children of a dead postmaster keep the stale 5432 listener open -> connects hang
        foreach ($k in $kids) {
            if ($pmIds -notcontains $k.ParentProcessId) {
                Stop-Process -Id $k.ProcessId -Force -ErrorAction SilentlyContinue
                Write-Output ("  killed orphan " + $k.ProcessId)
            }
        }
        if ($pm.Count -gt 0) {
            # a postmaster is alive (maybe mid crash-recovery): never start a second one
            for ($i = 0; $i -lt 80; $i++) {
                if (Test-PgReady) { Write-Output ("  postgres already running (pid " + $pm[0].ProcessId + "), ready"); break }
                Start-Sleep -Seconds 3
            }
            if (-not (Test-PgReady)) { throw "postgres process alive but not ready within 240s (check data\pg.log)" }
            break
        }
        Launch ('"' + (Join-Path $PgBin "pg_ctl.exe") + '" start -D "' + $PgData + '" -l "' + (Join-Path $PgData "pg.log") + '" -w -t 240') $PgData
        # crash recovery + data-dir fsync retry take ~45s after an unclean stop
        for ($i = 0; $i -lt 80; $i++) {
            Start-Sleep -Seconds 3
            if (Test-PgReady) { Write-Output ("  postgres ready after ~" + ($i * 3) + "s"); break }
        }
        if (-not (Test-PgReady)) { throw "postgres did not become ready within 240s (check data\pg.log)" }
    }
}
