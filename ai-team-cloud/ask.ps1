param(
    [string]$BaseUrl = $env:AI_TEAM_URL
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($BaseUrl)) {
    $BaseUrl = Read-Host "Enter the AI Team service URL (https://...onrender.com)"
}

$BaseUrl = $BaseUrl.Trim().TrimEnd("/")

if (-not $BaseUrl.StartsWith("https://")) {
    throw "The service URL must begin with https://"
}

$message = Read-Host "Enter your task"
if ([string]::IsNullOrWhiteSpace($message)) {
    throw "Task cannot be empty."
}

$secureToken = Read-Host "AI Team access token" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)

try {
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    $headers = @{ Authorization = "Bearer $token" }
    $body = @{ message = $message } | ConvertTo-Json -Compress

    Write-Host "Sending task to the cloud team. The free service may need time to wake up..."
    $result = Invoke-RestMethod -Uri "$BaseUrl/api/chat" -Method Post -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 240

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
    Write-Host "Response saved to: $output"
    Start-Process $output
}
catch {
    Write-Host ""
    Write-Host "Request failed:" -ForegroundColor Red
    if ($_.ErrorDetails.Message) {
        Write-Host $_.ErrorDetails.Message
    } else {
        Write-Host $_.Exception.Message
    }
}
finally {
    if ($ptr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
    $token = $null
}
