# Crea (o actualiza) el job de Cloud Scheduler que dispara el respaldo diario de la BD.
#
# Que hace:
#   1. Lee CRON_TOKEN de tu .env (el mismo valor que ya subiste a Secret Manager y
#      desplegaste en Cloud Run).
#   2. Obtiene la URL real del servicio de Cloud Run.
#   3. Habilita la API de Cloud Scheduler (gratis: 3 jobs por cuenta de facturacion).
#   4. Crea el job "kiosko-respaldo-diario": todos los dias a las 03:00 hora de Lima
#      hace POST <url>/tareas/diaria con el header X-Cron-Token. Si ya existe, lo actualiza.
#
# Costo: 1 job de Cloud Scheduler + 1 peticion diaria a Cloud Run = dentro de la capa
# gratuita. El archivo del respaldo se guarda en Google Drive, no en Google Cloud.
#
# Requisitos ANTES de correrlo:
#   - CRON_TOKEN en el .env  (generar: python -c "import secrets; print(secrets.token_urlsafe(32))")
#   - Haber desplegado el backend con ese CRON_TOKEN (subir-secretos.ps1 -Redeploy,
#     o desplegar.ps1, que lo toma solo del .env).
#   - gcloud autenticado con una cuenta owner/editor del proyecto.
#
# Uso (desde backend/):
#   .\scripts\crear-cron-respaldo.ps1 -DryRun     # muestra lo que haria, sin crear nada
#   .\scripts\crear-cron-respaldo.ps1
#   .\scripts\crear-cron-respaldo.ps1 -Project minimarket-oregon-9669 -Service minimarket -Region us-west1
#
# Probarlo despues (no espera a las 3 AM):
#   gcloud scheduler jobs run kiosko-respaldo-diario --location <region> --project <proyecto>
param(
    [string]$EnvFile  = ".env",
    [string]$Project  = "",                 # vacio = proyecto activo de gcloud
    [string]$Service  = "kiosko-backend",
    [string]$Region   = "us-west2",         # region del servicio de Cloud Run
    [string]$SchedulerRegion = "",          # vacio = la misma que -Region
    [string]$Job      = "kiosko-respaldo-diario",
    [string]$Schedule = "0 3 * * *",        # cron: minuto hora dia mes dia-semana
    [string]$TimeZone = "America/Lima",
    [switch]$DryRun
)

# Continue (NO Stop): gcloud escribe a stderr en casos normales (p. ej. NOT_FOUND al
# verificar si el job existe). El exito se controla por $LASTEXITCODE.
$ErrorActionPreference = "Continue"

function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; exit 1 }

Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    if (-not $SchedulerRegion) { $SchedulerRegion = $Region }
    if (-not (Test-Path $EnvFile)) { Fail "No encuentro '$EnvFile' dentro de backend/." }

    # ------------------------------------------------------------ 1. CRON_TOKEN del .env
    $token = ""
    foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
        $t = $line.Trim()
        if ($t.StartsWith("CRON_TOKEN=")) {
            $token = $t.Substring("CRON_TOKEN=".Length).Trim().Trim('"').Trim("'")
        }
    }
    if (-not $token) {
        Fail "CRON_TOKEN esta vacio en $EnvFile. Genera uno con: python -c `"import secrets; print(secrets.token_urlsafe(32))`""
    }
    if ($token.Length -lt 24) { Fail "CRON_TOKEN es muy corto (minimo 24 caracteres)." }
    if ($token -match '[,=\s]') { Fail "CRON_TOKEN no puede tener comas, '=' ni espacios (usa token_urlsafe)." }

    # ------------------------------------------------------------ 2. Proyecto y URL
    if (-not $Project) { $Project = (& gcloud config get-value project 2>$null | Out-String).Trim() }
    if (-not $Project) { Fail "No hay proyecto. Usa -Project o 'gcloud config set project ID'." }

    $url = (& gcloud run services describe $Service --region $Region --project $Project --format="value(status.url)" 2>$null | Out-String).Trim()
    if (-not $url) { Fail "No encontre el servicio '$Service' en $Region (proyecto $Project). Revisa -Service / -Region." }
    $uri = "$url/tareas/diaria"

    Write-Host "`n=== Cron de respaldo diario ===" -ForegroundColor Cyan
    Write-Host ("Proyecto  : {0}" -f $Project)
    Write-Host ("Job       : {0} (region {1})" -f $Job, $SchedulerRegion)
    Write-Host ("Horario   : '{0}' en {1}" -f $Schedule, $TimeZone)
    Write-Host ("Llama a   : POST {0}" -f $uri)
    Write-Host ("Header    : X-Cron-Token = (de {0}, {1} caracteres)" -f $EnvFile, $token.Length)
    Write-Host  "Reintentos: 2, con espera minima de 5 min"

    if ($DryRun) { Write-Host "`n-DryRun: no se creo nada." -ForegroundColor Yellow; return }

    # ------------------------------------------------------------ 3. API
    Write-Host "`n[1/2] Habilitando la API de Cloud Scheduler..." -ForegroundColor Cyan
    & gcloud services enable cloudscheduler.googleapis.com --project $Project
    if ($LASTEXITCODE -ne 0) { Fail "No se pudo habilitar cloudscheduler.googleapis.com (permisos o facturacion)." }

    # ------------------------------------------------------------ 4. Crear o actualizar
    $comunes = @(
        "--location=$SchedulerRegion", "--project=$Project",
        "--schedule=$Schedule", "--time-zone=$TimeZone",
        "--uri=$uri", "--http-method=POST",
        "--attempt-deadline=5m",
        "--max-retry-attempts=2", "--min-backoff=5m", "--max-backoff=15m"
    )

    & gcloud scheduler jobs describe $Job --location=$SchedulerRegion --project=$Project 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[2/2] El job ya existe: actualizando..." -ForegroundColor Cyan
        & gcloud scheduler jobs update http $Job @comunes "--update-headers=X-Cron-Token=$token"
    } else {
        Write-Host "[2/2] Creando el job..." -ForegroundColor Cyan
        & gcloud scheduler jobs create http $Job @comunes "--headers=X-Cron-Token=$token"
    }
    if ($LASTEXITCODE -ne 0) { Fail "No se pudo crear/actualizar el job." }

    Write-Host "`nListo. El respaldo correra todos los dias a las 03:00 ($TimeZone)." -ForegroundColor Green
    Write-Host "Para probarlo ahora mismo:" -ForegroundColor Yellow
    Write-Host "  gcloud scheduler jobs run $Job --location=$SchedulerRegion --project=$Project" -ForegroundColor Yellow
    Write-Host "Luego revisa la pantalla Respaldos (o Drive > respaldos/AAAA/MM/)." -ForegroundColor Yellow
}
finally {
    Pop-Location
}
