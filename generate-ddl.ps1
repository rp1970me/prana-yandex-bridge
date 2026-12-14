# FILE_BUILD: bld-20261214T0735Z-e85eb122 | generate-ddl.ps1
[CmdletBinding()]
param(
    [string]$OutDir = (Join-Path (Get-Location).Path "db"),
    [string]$Endpoint = "grpcs://ydb.serverless.yandexcloud.net:2135",
    [string]$Database = "/ru-central1/b1gkboi7c3gsfri54ep9/etnu729ga3o5ar7gemj5",
    [string[]]$Tables = @(
        "co2_lookahead_state",
        "co2_regulation_rules",
        "device_states",
        "device_states_backup",
        "prana_room_profiles",
        "telemetry_points",
        "user_credentials"
    ),
    [switch]$LiveFromYdb
)

$ErrorActionPreference = "Stop"

if (-not $LiveFromYdb) {
    Write-Warning "Static DDL fallback was removed to prevent schema drift. Canonical schema lives in db/schema.yql; run with -LiveFromYdb to dump live YDB DDL."
    return
}

if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$schemaPath = Join-Path $OutDir "schema.yql"
$utcNow = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

if (-not (Get-Command ydb -ErrorAction SilentlyContinue)) {
    throw "ydb CLI not found in PATH. Install ydb CLI to use -LiveFromYdb."
}

if (-not $env:YDB_TOKEN -and (Get-Command yc -ErrorAction SilentlyContinue)) {
    $env:YDB_TOKEN = (& yc iam create-token).Trim()
}

$chunks = New-Object System.Collections.Generic.List[string]
$chunks.Add("-- YDB DDL schema dump: $Database")
$chunks.Add("-- Generated (UTC): $utcNow")
$chunks.Add("")

foreach ($tbl in $Tables) {
    $desc = & ydb -e $Endpoint -d $Database scheme describe --format yql $tbl 2>&1
    if ($LASTEXITCODE -eq 0 -and $desc) {
        $chunks.Add("-- Table: $tbl")
        $chunks.Add((($desc | ForEach-Object { [string]$_ }) -join "`n").Trim())
        $chunks.Add("")
    }
    else {
        $errText = (($desc | ForEach-Object { [string]$_ }) -join " ").Trim()
        Write-Warning "Failed to describe table '$tbl': $errText"
    }
}

$content = ($chunks -join "`n").TrimEnd() + "`n"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText($schemaPath, $content, $utf8NoBom)
Write-Host "DDL saved to: $schemaPath" -ForegroundColor Green
# BUILD_END: bld-20261214T0735Z-e85eb122 | generate-ddl.ps1 | add prana_room_profiles to $Tables
