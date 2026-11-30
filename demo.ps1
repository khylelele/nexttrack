<#
NextTrack demo script (for a screen recording).

HOW TO RUN
  Option 1 - start the server yourself (two terminals), from the NextTrack folder:
    Terminal 1:
      Get-Content .env | ForEach-Object { if ($_ -match '^\s*LB_TOKEN\s*=\s*(.+)$') { $env:LB_TOKEN = $Matches[1].Trim() } }
      $env:NEXTTRACK_STRATEGY = "similarity"
      .\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
    Terminal 2:
      powershell -ExecutionPolicy Bypass -File .\demo.ps1

  Option 2 - let the script start (and afterwards stop) the server, one terminal:
      powershell -ExecutionPolicy Bypass -File .\demo.ps1 -StartServer

  -NoPause skips the "Press Enter" prompts (for a dry run before recording).

The token is read from .env silently and is never printed. Only four requests reach
ListenBrainz-backed scoring (A, B x2, C), and B reuses A's input track, so most of its
data comes from the server's cache. Request D is rejected by validation and makes no upstream call.
#>
param(
    [switch]$StartServer,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

$Url = 'http://127.0.0.1:8000/api/v1/next-track'
$Seed = '8f3471b5-7e6a-48da-86a9-c1c07a0f47ae'   # Rick Astley - Never Gonna Give You Up
$Second = 'de798de6-70fc-49f6-b580-339cd2e62052' # Michael Jackson - Beat It

$Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = 'python' }

# ---- Load LB_TOKEN from .env without printing anything ----
$envFile = Join-Path $PSScriptRoot '.env'
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*LB_TOKEN\s*=\s*(.+?)\s*$') {
            $env:LB_TOKEN = $Matches[1].Trim('"', "'")
        }
    }
}
$tokenStatus = 'missing'
if ($env:LB_TOKEN) { $tokenStatus = 'loaded' }

# ---- Helpers ----
$Esc = [char]27
function Write-Step([string]$Title) {
    Write-Host ''
    Write-Host ("$Esc[1m" + "==== $Title ====" + "$Esc[0m") -ForegroundColor Cyan
    if (-not $NoPause) { [void](Read-Host 'Press Enter') }
}

function Invoke-NextTrack([hashtable]$Body) {
    $json = $Body | ConvertTo-Json -Depth 5 -Compress
    Write-Host "POST $Url" -ForegroundColor DarkGray
    Write-Host $json -ForegroundColor DarkGray
    $timer = [Diagnostics.Stopwatch]::StartNew()
    try {
        $result = Invoke-RestMethod -Uri $Url -Method Post -Body $json -ContentType 'application/json'
        $timer.Stop()
        Write-Host ''
        Write-Host 'HTTP 200' -ForegroundColor Green
        Write-Host ($result | ConvertTo-Json -Depth 5)
    } catch {
        # Error responses (400 validation, 404 no candidates, 502 upstream down): show status and body.
        $timer.Stop()
        $status = 'error'
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        $respBody = $_.ErrorDetails.Message
        if (-not $respBody -and $_.Exception.Response) {
            $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
            $respBody = $reader.ReadToEnd()
        }
        if (-not $respBody) { $respBody = $_.Exception.Message }
        Write-Host ''
        Write-Host "HTTP $status" -ForegroundColor Yellow
        try { Write-Host ($respBody | ConvertFrom-Json | ConvertTo-Json -Depth 5) } catch { Write-Host $respBody }
    }
    Write-Host ("({0:N2} s)" -f $timer.Elapsed.TotalSeconds) -ForegroundColor DarkGray
}

function Test-Server {
    try {
        # GET is not allowed on this endpoint: a 405 still proves the server is up.
        Invoke-WebRequest -Uri $Url -Method Get -UseBasicParsing -TimeoutSec 2 | Out-Null
        return $true
    } catch [System.Net.WebException] {
        return ($null -ne $_.Exception.Response)
    } catch {
        return $false
    }
}

$server = $null
try {
    Write-Host ("$Esc[1m" + 'NextTrack - stateless next-track recommendation API' + "$Esc[0m") -ForegroundColor Green
    Write-Host "ListenBrainz token: $tokenStatus" -ForegroundColor DarkGray

    if ($StartServer) {
        $env:NEXTTRACK_STRATEGY = 'similarity'
        $server = Start-Process -FilePath $Python -ArgumentList 'manage.py', 'runserver', '127.0.0.1:8000', '--noreload' `
            -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
        $ready = $false
        for ($i = 0; $i -lt 40 -and -not $ready; $i++) { Start-Sleep -Milliseconds 250; $ready = Test-Server }
        if (-not $ready) { throw 'The server did not start on 127.0.0.1:8000.' }
        Write-Host 'Server started (strategy: similarity).' -ForegroundColor DarkGray
    }

    # 1. Tests
    Write-Step '1. Automated tests (offline, fake ListenBrainz responses)'
    $testOutput = & cmd /c "`"$Python`" manage.py test 2>&1"
    $summary = $testOutput | Where-Object { $_ -match '^(Ran \d+ tests|OK|FAILED)' }
    $summary | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { Write-Host 'Tests failed - full output follows.' -ForegroundColor Red; $testOutput | Write-Host }

    if (-not (Test-Server)) {
        throw "No server on 127.0.0.1:8000. Start it with NEXTTRACK_STRATEGY=similarity, or rerun with -StartServer."
    }

    # 2. Request A
    Write-Step '2. Request A - one input track, likes synth-pop, balanced settings'
    Invoke-NextTrack @{ tracks = @($Seed); preferences = @{ tags = @('synth-pop'); diversity = 0.7; discovery = 0.5 } }

    # 3. Request B - diversity changes the pick
    Write-Step '3a. Request B - same input, diversity 0.0 (same artist is fine)'
    Invoke-NextTrack @{ tracks = @($Seed); preferences = @{ tags = @('synth-pop'); diversity = 0.0; discovery = 0.5 } }

    Write-Step '3b. Request B - same input, diversity 1.0 (avoid the same artist)'
    Invoke-NextTrack @{ tracks = @($Seed); preferences = @{ tags = @('synth-pop'); diversity = 1.0; discovery = 0.5 } }

    # 4. Request C
    Write-Step '4. Request C - two input tracks, era 1980-1995, diversity 1.0'
    Invoke-NextTrack @{ tracks = @($Seed, $Second); preferences = @{ era = @(1980, 1995); diversity = 1.0 } }

    # 5. Request D - validation
    Write-Step '5. Request D - invalid request (empty track list) is rejected'
    Invoke-NextTrack @{ tracks = @() }   # the 400 is caught inside and its body printed

    Write-Host ''
    Write-Host ("$Esc[1m" + 'Demo complete.' + "$Esc[0m") -ForegroundColor Green
}
finally {
    if ($server -and -not $server.HasExited) {
        Stop-Process -Id $server.Id -Force
        Write-Host 'Server stopped.' -ForegroundColor DarkGray
    }
}
