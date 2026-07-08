# ClippingNews 자동 수집 스크립트 (작업 스케줄러용)
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -Path $PSScriptRoot
$logDir = Join-Path $PSScriptRoot 'logs'
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$log = Join-Path $logDir ("collect-" + (Get-Date -Format 'yyyyMMdd') + ".log")
"=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') 수집 시작 ===" | Out-File $log -Append -Encoding utf8
python -m app run 2>&1 | Out-File $log -Append -Encoding utf8
"=== 완료 ===" | Out-File $log -Append -Encoding utf8
