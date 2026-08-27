<#
.SYNOPSIS
    BambooChat Windows 방화벽 규칙 설정 및 제거 스크립트 (Private 프로필 전용)

.DESCRIPTION
    BambooChat HTTPS LAN 운영을 위해 Windows Defender 방화벽의 "개인(Private)" 네트워크 프로필에서
    인바운드 TCP 443(HTTPS) 및 TCP 80(HTTP 자동 리다이렉트) 포트를 허용하거나 제거합니다.
    공용(Public) 네트워크 프로필은 보안을 위해 일절 수정하지 않습니다.

.PARAMETER Action
    'Enable' (기본값): 방화벽 규칙을 추가/활성화합니다.
    'Remove': 등록된 BambooChat 방화벽 규칙을 완전히 제거(롤백)합니다.

.EXAMPLE
    .\configure_firewall.ps1 -Action Enable
    .\configure_firewall.ps1 -Action Remove
#>

[CmdletBinding()]
param(
    [ValidateSet('Enable', 'Remove')]
    [string]$Action = 'Enable'
)

# 1. 관리자 권한 확인
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "이 스크립트는 관리자 권한으로 실행해야 합니다. PowerShell을 '관리자 권한으로 실행'한 후 다시 시도하세요."
    exit 1
}

$rule443Name = "BambooChat HTTPS Inbound (TCP 443)"
$rule80Name  = "BambooChat HTTP Redirect Inbound (TCP 80)"

if ($Action -eq 'Remove') {
    Write-Host "BambooChat 방화벽 규칙을 제거합니다..." -ForegroundColor Yellow
    Remove-NetFirewallRule -DisplayName $rule443Name -ErrorAction SilentlyContinue
    Remove-NetFirewallRule -DisplayName $rule80Name -ErrorAction SilentlyContinue
    Write-Host "✅ BambooChat 방화벽 규칙이 성공적으로 제거되었습니다." -ForegroundColor Green
    exit 0
}

Write-Host "BambooChat HTTPS LAN 방화벽 규칙을 등록합니다 (Private 프로필 전용)..." -ForegroundColor Cyan

# 기존 규칙 정리 후 재생성
Remove-NetFirewallRule -DisplayName $rule443Name -ErrorAction SilentlyContinue
Remove-NetFirewallRule -DisplayName $rule80Name -ErrorAction SilentlyContinue

# TCP 443 (HTTPS) - Private 프로필 전용
New-NetFirewallRule -DisplayName $rule443Name `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort 443 `
    -Profile Private `
    -Description "BambooChat HTTPS LAN access on private network profile" | Out-Null

# TCP 80 (HTTP Redirect) - Private 프로필 전용
New-NetFirewallRule -DisplayName $rule80Name `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort 80 `
    -Profile Private `
    -Description "BambooChat HTTP to HTTPS redirect on private network profile" | Out-Null

Write-Host "✅ 방화벽 규칙 등록 완료:" -ForegroundColor Green
Write-Host "  - $rule443Name (TCP 443 -> Allow on Private profile)"
Write-Host "  - $rule80Name (TCP 80 -> Allow on Private profile)"
Write-Host "`n롤백(규칙 제거) 방법: .\scripts\configure_firewall.ps1 -Action Remove" -ForegroundColor DarkGray
