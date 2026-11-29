param(
    [string]$BaseUrl = "https://ai-team-cloud.onrender.com"
)

$ErrorActionPreference = "Stop"
$BaseUrl = $BaseUrl.Trim().TrimEnd("/")
if (-not $BaseUrl.StartsWith("https://")) { throw "The service URL must begin with https://" }

$SessionFile = Join-Path $env:LOCALAPPDATA "AI-Team\session.dpapi"

function Save-LocalSessionToken([string]$Token) {
    $folder = Split-Path $SessionFile
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
    $secure = ConvertTo-SecureString -String $Token -AsPlainText -Force
    $protected = ConvertFrom-SecureString -SecureString $secure
    Set-Content -Path $SessionFile -Value $protected -Encoding ascii
}

function Read-LocalSessionToken {
    if (-not (Test-Path $SessionFile)) { return $null }
    try {
        $protected = Get-Content -Path $SessionFile -Raw
        $secure = ConvertTo-SecureString -String $protected
        $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
    } catch {
        Remove-Item $SessionFile -Force -ErrorAction SilentlyContinue
        return $null
    }
}

function Connect-AITeam {
    Write-Host "Starting app-session sign-in..." -ForegroundColor Cyan
    $device = Invoke-RestMethod -Uri "$BaseUrl/api/auth/device/start" -Method Post -TimeoutSec 30
    Write-Host ""
    Write-Host "Open this page to approve access:" -ForegroundColor Yellow
    Write-Host $device.verification_uri_complete
    Write-Host "Verification code: $($device.user_code)" -ForegroundColor Green
    Write-Host ""
    Write-Host "This sign-in only opens an app session. Model calls use the OpenRouter Free route; Pollinations inference is not used." -ForegroundColor Yellow
    Start-Process $device.verification_uri_complete

    $deadline = (Get-Date).AddSeconds([int]$device.expires_in)
    $interval = [Math]::Max(5, [int]$device.interval)

    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds $interval
        $body = @{ flow_id = $device.flow_id } | ConvertTo-Json -Compress
        $poll = Invoke-RestMethod -Uri "$BaseUrl/api/auth/device/poll" -Method Post -ContentType "application/json" -Body $body -TimeoutSec 30

        if ($poll.status -eq "authorized" -and -not [string]::IsNullOrWhiteSpace($poll.session_token)) {
            Save-LocalSessionToken -Token $poll.session_token
            Write-Host "App session connected. Session token saved with Windows encryption." -ForegroundColor Green
            return $poll.session_token
        }

        if ($poll.status -eq "pending") {
            $interval = [Math]::Max($interval, [int]$poll.interval)
            Write-Host "Waiting for approval..." -ForegroundColor DarkGray
            continue
        }

        throw "Unexpected sign-in response."
    }

    throw "Sign-in code expired. Run the script again."
}

$status = Invoke-RestMethod -Uri "$BaseUrl/api/free-models" -TimeoutSec 20
if (-not $status.provider_configured) {
    throw "OpenRouter is not configured on the cloud service. The administrator must add OPENROUTER_API_KEY in Render. No model request was sent."
}

$sessionToken = Read-LocalSessionToken
$sessionValid = $false
if (-not [string]::IsNullOrWhiteSpace($sessionToken)) {
    try {
        $check = Invoke-RestMethod -Uri "$BaseUrl/api/auth/session" -Method Get -Headers @{ Authorization = "Bearer $sessionToken" } -TimeoutSec 20
        $sessionValid = [bool]$check.authenticated
    } catch { $sessionValid = $false }
}

if (-not $sessionValid) {
    Remove-Item $SessionFile -Force -ErrorAction SilentlyContinue
    $sessionToken = Connect-AITeam
}

Write-Host "Enter your task now. Do not enter the device verification code as the task." -ForegroundColor Yellow
$message = Read-Host "Enter your task"
if ([string]::IsNullOrWhiteSpace($message)) { throw "Task cannot be empty." }

try {
    $headers = @{ Authorization = "Bearer $sessionToken" }
    $body = @{ message = $message } | ConvertTo-Json -Compress
    Write-Host "Sending task to the cloud AI team..." -ForegroundColor Cyan

    $result = Invoke-RestMethod -Uri "$BaseUrl/api/chat" -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 300

    $safeAnswer = [System.Net.WebUtility]::HtmlEncode([string]$result.answer)
    $page = @"
<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Team Response</title>
<style>
body{font-family:Tahoma,Arial,sans-serif;background:#f3f5f7;color:#18212b;padding:24px;line-height:2;direction:rtl;text-align:right}
main{max-width:900px;margin:24px auto;background:white;border:1px solid #e2e7eb;border-radius:16px;padding:24px}
h2{color:#176b48}
#answer{white-space:pre-wrap;overflow-wrap:anywhere}
</style>
</head>
<body><main>
<h2>پاسخ تیم هوش مصنوعی</h2>
<div id="answer">$safeAnswer</div>
</main></body>
</html>
"@

    $output = Join-Path $HOME "AI-Team\response.html"
    New-Item -ItemType Directory -Path (Split-Path $output) -Force | Out-Null
    Set-Content -Path $output -Value $page -Encoding utf8
    Write-Host "Response saved to: $output" -ForegroundColor Green
    Start-Process $output
}
catch {
    Write-Host ""
    Write-Host "Request failed:" -ForegroundColor Red
    if ($_.ErrorDetails.Message) { Write-Host $_.ErrorDetails.Message }
    else { Write-Host $_.Exception.Message }
}
