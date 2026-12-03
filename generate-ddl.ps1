[CmdletBinding()]
param(
    [string]$OutDir = (Join-Path (Get-Location).Path "db"),
    [string]$Endpoint = "grpcs://ydb.serverless.yandexcloud.net:2135",
    [string]$Database = "/ru-central1/b1gkboi7c3gsfri54ep9/etnu729ga3o5ar7gemj5",
    [string[]]$Tables = @(
        "co2_lookahead_state",
        "device_states",
        "device_states_backup",
        "telemetry_points",
        "user_credentials"
    ),
    [switch]$LiveFromYdb
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$schemaPath = Join-Path $OutDir "schema.yql"
$utcNow = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

if ($LiveFromYdb) {
    if (-not (Get-Command ydb -ErrorAction SilentlyContinue)) {
        throw "ydb CLI not found in PATH. Run without -LiveFromYdb or install ydb CLI."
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
}
else {
    $content = @"
-- YDB DDL schema for Prana Yandex Bridge
-- Database: $Database ($Endpoint)
-- Generated (UTC): $utcNow

CREATE TABLE device_states (
    user_id Utf8 NOT NULL,
    device_id Utf8 NOT NULL,
    device_name Utf8,
    co2_source Utf8,
    sensor_id Utf8,
    mini_heater Bool,
    is_on Bool,
    speed Utf8,
    co2_ppm Double,
    co2_level Utf8,
    temperature Double,
    humidity Double,
    last_command_at Timestamp,
    updated_at Timestamp,
    PRIMARY KEY (user_id, device_id)
);

CREATE TABLE telemetry_points (
    user_id Utf8 NOT NULL,
    device_id Utf8 NOT NULL,
    ts Timestamp NOT NULL,
    device_name Utf8,
    co2_ppm Double,
    temperature_c Double,
    humidity_pct Double,
    target_speed Utf8,
    applied_speed Utf8,
    is_on Bool,
    mini_heater Bool,
    defrost Bool,
    status Utf8,
    expires_at Timestamp,
    PRIMARY KEY (user_id, device_id, ts)
)
WITH (
    TTL = Interval("PT0S") ON expires_at
);

CREATE TABLE user_credentials (
    user_id Utf8 NOT NULL,
    email Utf8,
    password Utf8,
    updated_at Timestamp,
    PRIMARY KEY (user_id)
);

CREATE TABLE co2_lookahead_state (
    user_id Utf8 NOT NULL,
    device_id Utf8 NOT NULL,
    updated_at Timestamp,
    PRIMARY KEY (user_id, device_id)
);

CREATE TABLE device_states_backup (
    user_id Utf8 NOT NULL,
    device_id Utf8 NOT NULL,
    device_name Utf8,
    co2_source Utf8,
    sensor_id Utf8,
    mini_heater Bool,
    is_on Bool,
    speed Utf8,
    co2_ppm Double,
    co2_level Utf8,
    temperature Double,
    humidity Double,
    last_command_at Timestamp,
    updated_at Timestamp,
    PRIMARY KEY (user_id, device_id)
);
"@ + "`n"
}

$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText($schemaPath, $content, $utf8NoBom)
Write-Host "DDL saved to: $schemaPath" -ForegroundColor Green
