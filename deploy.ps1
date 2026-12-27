param(
    [string]$Branch = "main",
    [int]$Port = 8000,
    [switch]$SkipTests,
    [switch]$NoBrowser,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Write-Step($Message) {
    Write-Host "==> $Message" -ForegroundColor Cyan
}

# 1. Verify clean working tree (tracked files)
$dirty = git status --porcelain --untracked-files=no
if ($dirty) {
    Write-Error "Hay cambios locales sin commitear en archivos tracked. Haz commit o stash antes de desplegar.`n$dirty"
}

# 2. Consistent SQLite backup + integrity check before updating
$dbPath = Join-Path $PSScriptRoot "data\gastos.db"
$pythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$pipExe = Join-Path $PSScriptRoot ".venv\Scripts\pip.exe"
if (Test-Path $dbPath) {
    if ($DryRun) {
        Write-Step "[DRY-RUN] Crearia backup consistente (sqlite3.backup + PRAGMA integrity_check) de $dbPath en data\backups\ (keep=15)"
    } else {
        $backupRunner = if (Test-Path $pythonExe) { $pythonExe } else { "python" }
        $pyScript = @'
from pathlib import Path
import sqlite3, sys
from app.db import backup_database
db = Path(sys.argv[1])
dst = backup_database(db_path=db, reason="pre_deploy", keep=15)
if dst is None:
    raise SystemExit("Backup devolvio None")
conn = sqlite3.connect(str(dst))
try:
    res = conn.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    conn.close()
if res != "ok":
    raise SystemExit(f"PRAGMA integrity_check fallo: {res}")
print(dst)
'@
        $backupPath = $pyScript | & $backupRunner - $dbPath
        if ($LASTEXITCODE -ne 0 -or -not $backupPath) {
            throw "Fallo el backup consistente o la verificacion de integridad de $dbPath. Se aborta el deploy."
        }
        Write-Step "Backup verificado (integrity_check=ok): $backupPath"
    }
}

# 3. Pull latest release branch
$prevHead = (git rev-parse HEAD).Trim()
Write-Step "Consultando origin/$Branch..."
git fetch --tags origin
if ($LASTEXITCODE -ne 0) { throw "git fetch fallo" }
if ($DryRun) {
    Write-Step "[DRY-RUN] Omitiendo git checkout $Branch y git pull --ff-only origin $Branch"
    $newHead = $prevHead
} else {
    git checkout $Branch
    if ($LASTEXITCODE -ne 0) { throw "git checkout $Branch fallo" }
    git pull --ff-only origin $Branch
    if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only fallo" }
    $newHead = (git rev-parse HEAD).Trim()
}

# 4. Ensure .venv exists and update dependencies if requirements.txt changed
$pythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$pipExe = Join-Path $PSScriptRoot ".venv\Scripts\pip.exe"
if (-not (Test-Path $pythonExe)) {
    Write-Step "Creando .venv e instalando dependencias..."
    python -m venv .venv
    & $pipExe install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install fallo" }
} elseif ($prevHead -ne $newHead) {
    $changedFiles = git diff --name-only $prevHead $newHead
    if ($changedFiles -contains "requirements.txt") {
        Write-Step "requirements.txt cambio; actualizando dependencias..."
        & $pipExe install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw "pip install fallo" }
    }
}

# 5. Run verification tests before restarting service
if (-not $SkipTests) {
    Write-Step "Ejecutando tests de verificacion..."
    & $pythonExe -m pytest -q --ignore=tests/frontend
    if ($LASTEXITCODE -ne 0) { throw "pytest fallo; se aborta el reinicio del servidor." }

    if (Get-Command node -ErrorAction SilentlyContinue) {
        Get-ChildItem app/static/js/*.js | ForEach-Object {
            node --check $_.FullName
            if ($LASTEXITCODE -ne 0) { throw "node --check $($_.Name) fallo." }
        }
    }
}

# 6. Stop existing server listening on $Port
$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($DryRun) {
    if ($listeners) {
        $pids = ($listeners | Select-Object -ExpandProperty OwningProcess -Unique) -join ", "
        Write-Step "[DRY-RUN] Detendria proceso(s) en puerto $Port (PID: $pids)"
    } else {
        Write-Step "[DRY-RUN] No hay procesos escuchando en puerto $Port"
    }
    Write-Step "[DRY-RUN] Iniciaria uvicorn en http://127.0.0.1:$Port y verificaria /api/version"
    Write-Host "Dry-run OK -> Sin cambios productivos aplicados." -ForegroundColor Green
    exit 0
}

if ($listeners) {
    $pids = $listeners | Select-Object -ExpandProperty OwningProcess -Unique
    foreach ($procId in $pids) {
        if ($procId -and $procId -ne 0) {
            Write-Step "Deteniendo proceso previo en puerto $Port (PID $procId)..."
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 800
}

# 7. Start uvicorn in a minimized window and verify health
Write-Step "Iniciando Gestion Gastos en http://127.0.0.1:$Port ..."
$uvicornArgs = "-m uvicorn app.main:app --host 127.0.0.1 --port $Port"
Start-Process -FilePath $pythonExe -ArgumentList $uvicornArgs -WorkingDirectory $PSScriptRoot -WindowStyle Minimized | Out-Null

$healthUrl = "http://127.0.0.1:$Port/api/version"
$ready = $false
$deployedVersion = "desconocida"
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp = Invoke-RestMethod -Uri $healthUrl -Method Get -TimeoutSec 2
        if ($resp.version) {
            $deployedVersion = $resp.version
            $ready = $true
            break
        }
    } catch {
        # Still starting up
    }
}

if (-not $ready) {
    throw "El servidor no respondio en $healthUrl tras 15 segundos."
}

Write-Host "Deploy local OK -> Version $deployedVersion activa en http://127.0.0.1:$Port" -ForegroundColor Green
if (-not $NoBrowser) {
    Start-Process "http://127.0.0.1:$Port"
}
