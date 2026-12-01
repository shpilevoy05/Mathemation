$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$PgContainer = "mm-drill-pg"
$PingContainer = "mm-drill-ping"
$Network = "mm-drill-network"
$ToolsImage = "mm-drill-backup-tools"
$TempDirectory = Join-Path ([IO.Path]::GetTempPath()) ("mm-drill-" + [guid]::NewGuid().ToString("N"))
$CreatedContainers = [System.Collections.Generic.HashSet[string]]::new()
$NetworkCreated = $false
$ImageCreated = $false
$SavedEnvironment = @{}
$ManagedVariables = @(
    "DJANGO_DEBUG", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
    "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_SSLMODE", "POSTGRES_CONN_MAX_AGE"
)
$Database = "matemacia_drill"
$DatabaseUser = "postgres"
$DatabasePassword = 'drill password $ literal'

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed with exit code $LASTEXITCODE"
    }
}

function Test-DockerObject {
    param([string[]]$Arguments)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & docker @Arguments *> $null
    $exists = $LASTEXITCODE -eq 0
    $ErrorActionPreference = $previousPreference
    return $exists
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Content)
    [IO.File]::WriteAllText($Path, $Content, [Text.UTF8Encoding]::new($false))
}

function Wait-ForPostgres {
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        & docker exec $PgContainer pg_isready -h 127.0.0.1 -U $DatabaseUser -d $Database *> $null
        if ($LASTEXITCODE -eq 0) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "PostgreSQL drill container did not become ready"
}

function Start-PingCapture {
    if (Test-DockerObject @("container", "inspect", $PingContainer)) {
        throw "Refusing to touch existing container $PingContainer"
    }
    [void]$CreatedContainers.Add($PingContainer)
    Invoke-Checked docker @(
        "run", "--detach", "--name", $PingContainer, "--network", $Network,
        "nginx:1.27-alpine"
    )
}

function Read-And-Remove-PingCapture {
    Start-Sleep -Milliseconds 250
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $request = (& docker logs $PingContainer 2>&1 | Out-String).Trim()
    $ErrorActionPreference = $previousPreference
    Invoke-Checked docker @("rm", "--force", $PingContainer) | Out-Null
    [void]$CreatedContainers.Remove($PingContainer)
    $requestLine = $request -split "`r?`n" | Where-Object { $_.Contains("GET ") } | Select-Object -Last 1
    if ($requestLine) { return $requestLine.Trim() }
    return $request
}

function Invoke-ToolsContainer {
    param([string]$Name, [string]$EnvFile, [string]$Script, [string[]]$ScriptArguments = @())
    $arguments = @(
        "run", "--rm", "--name", $Name, "--network", $Network,
        "--mount", "type=bind,source=$Root,target=/repo,readonly",
        "--mount", "type=bind,source=$TempDirectory,target=/drill",
        "--env", "ENV_FILE=$EnvFile"
    ) + @($ToolsImage, "bash", $Script) + $ScriptArguments
    Invoke-Checked docker $arguments
}

function Get-TableCount {
    param([string]$TargetDatabase, [string]$Table)
    $sql = "SELECT count(*) FROM public.`"$Table`";"
    $result = & docker exec $PgContainer psql -U $DatabaseUser -d $TargetDatabase -At -c $sql
    if ($LASTEXITCODE -ne 0) { throw "Could not count $TargetDatabase.$Table" }
    return [int64]$result
}

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Virtual environment not found: $Python"
}

Set-Location $Root
foreach ($name in $ManagedVariables) {
    $SavedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

try {
    foreach ($name in @($PgContainer, $PingContainer, "mm-drill-backup", "mm-drill-restore", "mm-drill-check")) {
        if (Test-DockerObject @("container", "inspect", $name)) {
            throw "Refusing to touch existing container $name"
        }
    }
    if (Test-DockerObject @("network", "inspect", $Network)) {
        throw "Refusing to touch existing network $Network"
    }

    New-Item -ItemType Directory -Path $TempDirectory | Out-Null
    foreach ($directory in @("backups", "fail-backups", "private-media", "media", "restored-private", "restored-media")) {
        New-Item -ItemType Directory -Path (Join-Path $TempDirectory $directory) | Out-Null
    }
    Write-Utf8NoBom (Join-Path $TempDirectory "private-media\student-work.txt") "private student work"
    Write-Utf8NoBom (Join-Path $TempDirectory "media\public-file.txt") "public media"
    Write-Utf8NoBom (Join-Path $TempDirectory "pass phrase.txt") 'correct passphrase $ with spaces'
    Write-Utf8NoBom (Join-Path $TempDirectory "wrong-passphrase.txt") "wrong passphrase"

    Invoke-Checked docker @("network", "create", $Network)
    $NetworkCreated = $true

    $dockerfile = @'
FROM postgres:16-alpine
# The disposable drill image may run behind a TLS-intercepting desktop proxy.
RUN apk add --no-cache --no-check-certificate bash gnupg coreutils curl tar
'@
    $dockerfile | & docker build --tag $ToolsImage --file - .
    if ($LASTEXITCODE -ne 0) { throw "Could not build backup drill tools image" }
    $ImageCreated = $true

    Invoke-Checked docker @(
        "run", "--detach", "--name", $PgContainer, "--network", $Network,
        "--publish", "127.0.0.1::5432",
        "--env", "POSTGRES_DB=$Database",
        "--env", "POSTGRES_USER=$DatabaseUser",
        "--env", "POSTGRES_PASSWORD=$DatabasePassword",
        "postgres:16-alpine"
    )
    [void]$CreatedContainers.Add($PgContainer)
    Wait-ForPostgres
    $portLine = (& docker port $PgContainer 5432/tcp | Select-Object -First 1)
    if ($portLine -notmatch ':(\d+)$') { throw "Cannot determine PostgreSQL host port" }

    [Environment]::SetEnvironmentVariable("DJANGO_DEBUG", "1", "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_DB", $Database, "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_USER", $DatabaseUser, "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_PASSWORD", $DatabasePassword, "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_HOST", "127.0.0.1", "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_PORT", $Matches[1], "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_SSLMODE", "disable", "Process")
    [Environment]::SetEnvironmentVariable("POSTGRES_CONN_MAX_AGE", "0", "Process")
    Invoke-Checked $Python @("manage.py", "migrate", "--noinput")
    Invoke-Checked $Python @(
        "manage.py", "shell", "-c",
        "from django.contrib.auth import get_user_model; get_user_model().objects.create_user(username='drill-student', password='drill-only', role='student')"
    )

    $commonEnvironment = @"
POSTGRES_DB=$Database
POSTGRES_USER=$DatabaseUser
POSTGRES_PASSWORD='$DatabasePassword'
POSTGRES_HOST=$PgContainer
POSTGRES_PORT=5432
POSTGRES_SSLMODE=disable
BACKUP_DIR=/drill/backups
BACKUP_KEEP_DAYS=30
PRIVATE_MEDIA_DIR=/drill/private-media
MEDIA_DIR=/drill/media
BACKUP_PASSPHRASE_FILE='/drill/pass phrase.txt'
RESTORE_PRIVATE_MEDIA_DIR=/drill/restored-private
RESTORE_MEDIA_DIR=/drill/restored-media
"@
    Start-PingCapture
    Write-Utf8NoBom (Join-Path $TempDirectory "backup.env") ($commonEnvironment + "`nBACKUP_PING_URL=http://$PingContainer`n")
    Invoke-ToolsContainer "mm-drill-backup" "/drill/backup.env" "/repo/infra/production/backup.sh"
    $successPing = Read-And-Remove-PingCapture
    if ([string]::IsNullOrWhiteSpace($successPing)) { throw "Success ping was not captured" }

    $backupDirectory = Get-ChildItem -LiteralPath (Join-Path $TempDirectory "backups") -Directory | Sort-Object Name | Select-Object -Last 1
    if (-not $backupDirectory) { throw "Backup directory was not created" }
    $expectedEncrypted = @("db.dump.gpg", "db.toc.gpg", "private-media.tar.gz.gpg", "media.tar.gz.gpg")
    foreach ($artifact in $expectedEncrypted) {
        if (-not (Test-Path -LiteralPath (Join-Path $backupDirectory.FullName $artifact))) {
            throw "Missing encrypted artifact: $artifact"
        }
    }
    foreach ($plaintext in @("db.dump", "db.toc", "private-media.tar.gz", "media.tar.gz")) {
        if (Test-Path -LiteralPath (Join-Path $backupDirectory.FullName $plaintext)) {
            throw "Plaintext artifact was retained: $plaintext"
        }
    }
    $containerBackup = "/drill/backups/$($backupDirectory.Name)"
    $permissionCheck = 'find ''{0}'' -maxdepth 0 -type d -perm 700 | grep -qxF ''{0}'' && ! find ''{0}'' -mindepth 1 -maxdepth 1 -type f ! -perm 600 | grep -q .' -f $containerBackup
    Invoke-Checked docker @(
        "run", "--rm", "--name", "mm-drill-check",
        "--mount", "type=bind,source=$TempDirectory,target=/drill",
        $ToolsImage, "bash", "-c",
        $permissionCheck
    )
    Write-Host "Backup permissions: directory=700; all files=600."
    Invoke-Checked docker @(
        "run", "--rm", "--name", "mm-drill-check", "--network", $Network,
        "--mount", "type=bind,source=$TempDirectory,target=/drill",
        $ToolsImage, "bash", "-c",
        "if pg_restore --list '$containerBackup/db.dump.gpg' >/dev/null 2>&1; then exit 1; fi; gpg --batch --pinentry-mode loopback --passphrase-file '/drill/pass phrase.txt' --list-packets '$containerBackup/db.dump.gpg' >/dev/null"
    )

    Invoke-ToolsContainer "mm-drill-restore" "/drill/backup.env" "/repo/infra/production/restore.sh" @($containerBackup)

    $tables = & docker exec $PgContainer psql -U $DatabaseUser -d $Database -At -c "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename;"
    if ($LASTEXITCODE -ne 0 -or -not $tables) { throw "Could not list source tables" }
    $mismatches = @()
    foreach ($table in $tables) {
        $sourceCount = Get-TableCount $Database $table
        $restoreCount = Get-TableCount "${Database}_restore" $table
        if ($sourceCount -ne $restoreCount) {
            $mismatches += "${table}: source=$sourceCount restore=$restoreCount"
        }
    }
    if ($mismatches.Count -gt 0) { throw "Row count mismatches: $($mismatches -join '; ')" }
    Write-Host "Row-count comparison: all $($tables.Count) public tables match."

    $privateHash = (Get-FileHash -Algorithm SHA256 (Join-Path $TempDirectory "private-media\student-work.txt")).Hash
    $restoredPrivateHash = (Get-FileHash -Algorithm SHA256 (Join-Path $TempDirectory "restored-private\student-work.txt")).Hash
    $mediaHash = (Get-FileHash -Algorithm SHA256 (Join-Path $TempDirectory "media\public-file.txt")).Hash
    $restoredMediaHash = (Get-FileHash -Algorithm SHA256 (Join-Path $TempDirectory "restored-media\public-file.txt")).Hash
    if ($privateHash -ne $restoredPrivateHash -or $mediaHash -ne $restoredMediaHash) {
        throw "Restored media hashes do not match"
    }

    Start-PingCapture
    $failingEnvironment = $commonEnvironment.Replace("POSTGRES_PASSWORD='$DatabasePassword'", "POSTGRES_PASSWORD='wrong database password'").Replace("BACKUP_DIR=/drill/backups", "BACKUP_DIR=/drill/fail-backups")
    Write-Utf8NoBom (Join-Path $TempDirectory "failing.env") ($failingEnvironment + "`nBACKUP_PING_URL=http://$PingContainer`n")
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & docker run --rm --name mm-drill-backup --network $Network `
        --mount "type=bind,source=$Root,target=/repo,readonly" `
        --mount "type=bind,source=$TempDirectory,target=/drill" `
        --env "ENV_FILE=/drill/failing.env" `
        $ToolsImage bash /repo/infra/production/backup.sh *> $null
    $failingExitCode = $LASTEXITCODE
    $ErrorActionPreference = $previousPreference
    if ($failingExitCode -eq 0) { throw "Backup with a wrong database password unexpectedly succeeded" }
    $failurePing = Read-And-Remove-PingCapture
    if (-not $failurePing.Contains("/fail")) { throw "Failure ping was not captured: $failurePing" }
    $failedRunDirectories = @(Get-ChildItem -LiteralPath (Join-Path $TempDirectory "fail-backups") -Directory | Where-Object { $_.Name -match '^20\d{6}-\d{6}$' })
    if ($failedRunDirectories.Count -ne 0) {
        throw "Failed backup directory was retained: $($failedRunDirectories.Name -join ', ')"
    }
    Write-Host "Failed backup cleanup: no timestamped run directory remains."

    $refusalEnvironment = $commonEnvironment.Replace("BACKUP_PASSPHRASE_FILE='/drill/pass phrase.txt'", "BACKUP_PASSPHRASE_FILE=") + "`nBACKUP_REMOTE=dummy:matemacia`n"
    Write-Utf8NoBom (Join-Path $TempDirectory "refusal.env") $refusalEnvironment
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $refusalOutput = (& docker run --rm --name mm-drill-backup --network $Network `
        --mount "type=bind,source=$Root,target=/repo,readonly" `
        --mount "type=bind,source=$TempDirectory,target=/drill" `
        --env "ENV_FILE=/drill/refusal.env" `
        $ToolsImage bash /repo/infra/production/backup.sh 2>&1 | Out-String).Trim()
    $refusalExitCode = $LASTEXITCODE
    $ErrorActionPreference = $previousPreference
    if ($refusalExitCode -eq 0 -or $refusalOutput -notmatch "Refusing off-site upload") {
        throw "Plaintext off-site upload was not refused: $refusalOutput"
    }

    Invoke-Checked docker @("run", "--rm", "--name", "mm-drill-check", "--mount", "type=bind,source=$Root,target=/repo,readonly", $ToolsImage, "bash", "-n", "/repo/infra/production/backup.sh", "/repo/infra/production/restore.sh")
    Write-Host "Ping capture (success): $($successPing.Split("`n")[0])"
    Write-Host "Ping capture (failure): $($failurePing.Split("`n")[0]); backup exit=$failingExitCode"
    Write-Host "Plaintext upload refusal: exit=$refusalExitCode; message confirmed."
    Write-Host "Encrypted artifacts reject pg_restore; GPG packet structure confirmed."
    Write-Host "Private and public media SHA-256 hashes match after restore."
    Write-Host "Backup drill passed."
}
finally {
    foreach ($container in @($PingContainer, $PgContainer)) {
        if ($CreatedContainers.Contains($container)) {
            & docker rm --force $container *> $null
        }
    }
    if ($NetworkCreated) { & docker network rm $Network *> $null }
    if ($ImageCreated) { & docker image rm --force $ToolsImage *> $null }
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    $resolvedTemp = [IO.Path]::GetFullPath($TempDirectory)
    if ($resolvedTemp.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase) -and (Split-Path $resolvedTemp -Leaf).StartsWith("mm-drill-")) {
        if (Test-Path -LiteralPath $resolvedTemp) { Remove-Item -LiteralPath $resolvedTemp -Recurse -Force }
    }
    foreach ($name in $ManagedVariables) {
        [Environment]::SetEnvironmentVariable($name, $SavedEnvironment[$name], "Process")
    }
}
