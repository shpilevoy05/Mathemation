$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$ContainerName = "mm-drill-nginx"
$CertContainerName = "mm-drill-nginx-cert"
$TempDirectory = Join-Path ([IO.Path]::GetTempPath()) ("mm-drill-nginx-" + [guid]::NewGuid().ToString("N"))
$ContainerCreated = $false
$CertContainerUsed = $false

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE" }
}

foreach ($candidate in @($ContainerName, $CertContainerName)) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & docker container inspect $candidate *> $null
    $containerExists = $LASTEXITCODE -eq 0
    $ErrorActionPreference = $previousPreference
    if ($containerExists) { throw "Refusing to touch existing container $candidate" }
}

try {
    foreach ($directory in @("static\css", "static\js", "static\img", "certs")) {
        New-Item -ItemType Directory -Path (Join-Path $TempDirectory $directory) -Force | Out-Null
    }
    Copy-Item -LiteralPath (Join-Path $Root "static\css\app.css") -Destination (Join-Path $TempDirectory "static\css\app.css")
    Copy-Item -LiteralPath (Join-Path $Root "static\js\app.js") -Destination (Join-Path $TempDirectory "static\js\app.js")
    $svgRows = 1..80 | ForEach-Object { "<text x=`"10`" y=`"$($_ * 2)`">Matemacia gzip drill vector content $_</text>" }
    $svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="200">' + ($svgRows -join "") + "</svg>"
    [IO.File]::WriteAllText(
        (Join-Path $TempDirectory "static\img\drill.svg"),
        $svg,
        [Text.UTF8Encoding]::new($false)
    )
    $CertContainerUsed = $true
    $certCommand = (
        "apk add --no-cache --no-check-certificate openssl >/dev/null && " +
        "openssl req -x509 -nodes -newkey rsa:2048 " +
        "-keyout /certs/privkey.pem -out /certs/fullchain.pem " +
        "-days 1 -subj /CN=localhost"
    )
    Invoke-Checked docker @(
        "run", "--rm", "--name", $CertContainerName,
        "--mount", "type=bind,source=$(Join-Path $TempDirectory 'certs'),target=/certs",
        "alpine", "sh", "-c", $certCommand
    )

    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = ([Net.IPEndPoint]$listener.LocalEndpoint).Port
    $listener.Stop()

    $ContainerCreated = $true
    Invoke-Checked docker @(
        "run", "--detach", "--name", $ContainerName,
        "--add-host", "web:127.0.0.1", "--publish", "127.0.0.1:${port}:443",
        "--mount", "type=bind,source=$(Join-Path $Root 'infra\production\nginx.conf'),target=/etc/nginx/conf.d/default.conf,readonly",
        "--mount", "type=bind,source=$(Join-Path $TempDirectory 'static'),target=/srv/static,readonly",
        "--mount", "type=bind,source=$(Join-Path $TempDirectory 'certs'),target=/etc/nginx/certs,readonly",
        "nginx:1.27-alpine"
    )
    Start-Sleep -Seconds 2

    Invoke-Checked docker @("exec", $ContainerName, "nginx", "-t")

    foreach ($relativePath in @("css/app.css", "js/app.js", "img/drill.svg")) {
        $url = "https://localhost:$port/static/$relativePath"
        $headers = & curl.exe -k -sI -H "Accept-Encoding: gzip" $url
        if ($LASTEXITCODE -ne 0) { throw "Header request failed for $relativePath" }
        $headerText = $headers -join "`n"
        if ($headerText -notmatch '(?im)^Content-Encoding:\s*gzip\s*$') {
            throw "Missing Content-Encoding for $relativePath"
        }
        if ($headerText -notmatch '(?im)^Vary:\s*Accept-Encoding\s*$') {
            throw "Missing Vary for $relativePath"
        }
        $wirePath = Join-Path $TempDirectory (($relativePath -replace "/", "-") + ".gz")
        & curl.exe -k -s -H "Accept-Encoding: gzip" -o $wirePath $url
        if ($LASTEXITCODE -ne 0) { throw "Body request failed for $relativePath" }
        $originalSize = (Get-Item -LiteralPath (Join-Path $TempDirectory "static\$relativePath")).Length
        $compressedSize = (Get-Item -LiteralPath $wirePath).Length
        Write-Host "$relativePath | Content-Encoding: gzip | Vary: Accept-Encoding | original=$originalSize compressed=$compressedSize"
    }
    Write-Host "nginx gzip drill passed."
}
finally {
    $cleanupPreference = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    if ($ContainerCreated) { & docker rm --force $ContainerName *> $null }
    if ($CertContainerUsed) { & docker rm --force $CertContainerName *> $null }
    $ErrorActionPreference = $cleanupPreference
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    $resolvedTemp = [IO.Path]::GetFullPath($TempDirectory)
    if ($resolvedTemp.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase) -and (Split-Path $resolvedTemp -Leaf).StartsWith("mm-drill-nginx-")) {
        if (Test-Path -LiteralPath $resolvedTemp) { Remove-Item -LiteralPath $resolvedTemp -Recurse -Force }
    }
}
