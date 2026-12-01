param(
    [switch]$Postgres
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$ContainerName = "mm-drill-pg"
$ContainerCreated = $false
$TempDirectory = $null
$SavedEnvironment = @{}
$ManagedVariables = @(
    "DJANGO_SETTINGS_MODULE", "DJANGO_DEBUG", "SQLITE_DB_PATH",
    "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_HOST",
    "POSTGRES_PORT", "POSTGRES_SSLMODE", "POSTGRES_CONN_MAX_AGE"
)

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed with exit code $LASTEXITCODE"
    }
}

function Set-ManagedEnvironment {
    param([string]$Name, [AllowEmptyString()][string]$Value)
    [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
}

function Wait-ForPostgres {
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        & docker exec $ContainerName pg_isready -h 127.0.0.1 -U postgres -d migration_drill *> $null
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "PostgreSQL drill container did not become ready"
}

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Virtual environment not found: $Python"
}

Set-Location $Root
foreach ($name in $ManagedVariables) {
    $SavedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

try {
    Set-ManagedEnvironment "DJANGO_SETTINGS_MODULE" "config.settings"
    Set-ManagedEnvironment "DJANGO_DEBUG" "1"
    Set-ManagedEnvironment "POSTGRES_CONN_MAX_AGE" "0"

    if ($Postgres) {
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & docker container inspect $ContainerName *> $null
        $containerExists = $LASTEXITCODE -eq 0
        $ErrorActionPreference = $previousPreference
        if ($containerExists) {
            throw "Refusing to touch existing container $ContainerName"
        }
        Invoke-Checked docker @(
            "run", "--detach", "--name", $ContainerName,
            "--publish", "127.0.0.1::5432",
            "--env", "POSTGRES_DB=migration_drill",
            "--env", "POSTGRES_USER=postgres",
            "--env", "POSTGRES_PASSWORD=migration drill password",
            "postgres:16-alpine"
        )
        $ContainerCreated = $true
        Wait-ForPostgres
        $portLine = (& docker port $ContainerName 5432/tcp | Select-Object -First 1)
        if ($portLine -notmatch ':(\d+)$') { throw "Cannot determine PostgreSQL host port" }
        Set-ManagedEnvironment "SQLITE_DB_PATH" $null
        Set-ManagedEnvironment "POSTGRES_DB" "migration_drill"
        Set-ManagedEnvironment "POSTGRES_USER" "postgres"
        Set-ManagedEnvironment "POSTGRES_PASSWORD" "migration drill password"
        Set-ManagedEnvironment "POSTGRES_HOST" "127.0.0.1"
        Set-ManagedEnvironment "POSTGRES_PORT" $Matches[1]
        Set-ManagedEnvironment "POSTGRES_SSLMODE" "disable"
        Write-Host "Migration cycle database: throwaway PostgreSQL container $ContainerName"
    }
    else {
        $TempDirectory = Join-Path ([IO.Path]::GetTempPath()) ("mm-migrations-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Path $TempDirectory | Out-Null
        Set-ManagedEnvironment "SQLITE_DB_PATH" (Join-Path $TempDirectory "migration-drill.sqlite3")
        foreach ($name in @("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_SSLMODE")) {
            Set-ManagedEnvironment $name $null
        }
        Write-Host "Migration cycle database: temporary SQLite file"
    }

    Invoke-Checked $Python @("manage.py", "migrate", "--noinput")

    $orderScript = @'
import django
django.setup()
from django.db.migrations.loader import MigrationLoader
loader = MigrationLoader(None, ignore_no_migrations=True)
nodes = []
seen = set()
for leaf in sorted(loader.graph.leaf_nodes()):
    for node in loader.graph.forwards_plan(leaf):
        if node not in seen:
            seen.add(node)
            nodes.append(node)
apps = []
for app_label, _migration_name in nodes:
    if app_label not in apps:
        apps.append(app_label)
print(chr(10).join(reversed(apps)))
'@
    $appOrder = & $Python -c $orderScript
    if ($LASTEXITCODE -ne 0) { throw "Could not calculate migration rollback order" }
    foreach ($appLabel in $appOrder) {
        if (-not [string]::IsNullOrWhiteSpace($appLabel)) {
            Invoke-Checked $Python @("manage.py", "migrate", $appLabel, "zero", "--noinput")
        }
    }

    Invoke-Checked $Python @("manage.py", "migrate", "--noinput")
    Invoke-Checked $Python @("manage.py", "makemigrations", "--check", "--dry-run")
    Write-Host "Migration forward -> zero -> forward cycle passed."
}
finally {
    if ($ContainerCreated) {
        & docker rm --force $ContainerName *> $null
    }
    if ($TempDirectory -and (Test-Path -LiteralPath $TempDirectory)) {
        Remove-Item -LiteralPath $TempDirectory -Recurse -Force
    }
    foreach ($name in $ManagedVariables) {
        Set-ManagedEnvironment $name $SavedEnvironment[$name]
    }
}
