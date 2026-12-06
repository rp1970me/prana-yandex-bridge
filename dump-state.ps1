# FILE_BUILD: bld-20261206T0138Z-a9c4e21b | dump-state.ps1
[CmdletBinding()]
param(
    [string]$Day = (Get-Date).ToString("yyyy-MM-dd"),
    [int]$TzOffsetHours = 3,
    [string]$OutDir = "",
    [string]$Bucket = "prana-co2-config-logs",
    [string]$Endpoint = "grpcs://ydb.serverless.yandexcloud.net:2135",
    [string]$Database = "/ru-central1/b1gkboi7c3gsfri54ep9/etnu729ga3o5ar7gemj5"
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command yc -ErrorAction SilentlyContinue)) {
    throw "yc CLI not found in PATH."
}
if (-not (Get-Command ydb -ErrorAction SilentlyContinue)) {
    throw "ydb CLI not found in PATH."
}

if (-not $OutDir) {
    $OutDir = Join-Path (Get-Location).Path (Join-Path "dumps" $Day)
}
if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

# 1. Скачивание логов из S3 с переименованием .log -> .txt
$prefix = "logs/${Day}_"
Write-Host "Listing S3 objects: s3://$Bucket/$prefix*" -ForegroundColor Cyan
$listJson = & yc storage s3api list-objects --bucket $Bucket --prefix $prefix --format json 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Failed to list S3 objects: $listJson"
}

$listObj = ($listJson -join "`n") | ConvertFrom-Json
$contents = @()
if ($null -ne $listObj -and $null -ne $listObj.contents) {
    $contents = @($listObj.contents)
}

if ($contents.Count -eq 0) {
    Write-Warning "No S3 logs found for prefix '$prefix'."
}
else {
    foreach ($item in $contents) {
        $key = [string]$item.key
        if (-not $key -or $key.EndsWith("/")) { continue }
        $baseName = [System.IO.Path]::GetFileName($key)
        $txtName = [System.IO.Path]::ChangeExtension($baseName, ".txt")
        $dstPath = Join-Path $OutDir $txtName

        & yc storage s3api get-object --bucket $Bucket --key $key $dstPath | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "Failed to download '$key'."
        }
        else {
            Write-Host "Saved log: $dstPath" -ForegroundColor Green
        }
    }
}

# 2. Снапшот данных из YDB (device_states, co2_regulation_rules, co2_lookahead_state и telemetry_points за текущие сутки)
$env:YDB_TOKEN = (& yc iam create-token).Trim()
if ($LASTEXITCODE -ne 0 -or -not $env:YDB_TOKEN) {
    throw "Failed to create YDB IAM token via yc iam create-token."
}

$tzSpan = [TimeSpan]::FromHours($TzOffsetHours)
$dayParsed = [DateTime]::ParseExact($Day, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture)
$startLocal = [DateTimeOffset]::new($dayParsed, $tzSpan)
$startUtc = $startLocal.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
$endUtc = $startLocal.AddDays(1).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

function Export-YdbQuery {
    param(
        [string]$Query,
        [string]$OutFile
    )
    $raw = & ydb -e $Endpoint -d $Database table query execute -q $Query --format json-unicode 2>&1
    if ($LASTEXITCODE -ne 0) {
        $errText = ($raw | ForEach-Object { [string]$_ }) -join "`n"
        Write-Warning "YDB query failed for ${OutFile}: $errText"
        return
    }
    $text = ($raw | ForEach-Object { [string]$_ }) -join "`n"
    [System.IO.File]::WriteAllText($OutFile, $text + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Saved YDB: $OutFile" -ForegroundColor Green
}

Export-YdbQuery `
    -Query "SELECT * FROM device_states ORDER BY user_id, device_id;" `
    -OutFile (Join-Path $OutDir "ydb_device_states_${Day}.txt")

Export-YdbQuery `
    -Query "SELECT * FROM co2_regulation_rules ORDER BY user_id, device_id;" `
    -OutFile (Join-Path $OutDir "ydb_co2_regulation_rules_${Day}.txt")

Export-YdbQuery `
    -Query "SELECT * FROM co2_lookahead_state ORDER BY user_id, device_id;" `
    -OutFile (Join-Path $OutDir "ydb_co2_lookahead_${Day}.txt")

Export-YdbQuery `
    -Query "SELECT * FROM telemetry_points WHERE ts >= Timestamp('$startUtc') AND ts < Timestamp('$endUtc') ORDER BY device_id, ts;" `
    -OutFile (Join-Path $OutDir "ydb_telemetry_points_${Day}.txt")

Write-Host "Done. Output directory: $OutDir" -ForegroundColor Cyan
# BUILD_END: bld-20261206T0138Z-a9c4e21b | dump-state.ps1 | always refresh YDB IAM token before executing queries
