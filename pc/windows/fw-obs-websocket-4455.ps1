#Requires -RunAsAdministrator
# obs-websocket（TCP 4455）入站只放行：本機、WireGuard 網段、一台指定裝置（例如用 Moblin 遙控 OBS 的手機）
# Inbound obs-websocket (TCP 4455) is allowed only from localhost, the WireGuard subnet and one device.
#
# 為什麼用封鎖規則：OBS 安裝時會建立放行所有來源的規則，而 Windows 防火牆的封鎖規則優先，
# 所以這裡把「允許清單以外」的範圍全部封鎖。
# Why a block rule: the OBS installer adds an allow-all rule, and block rules win in Windows Firewall.
#
# 下面 $block 是用這組範例值算出來的：本機 127.0.0.0/8、WireGuard 192.168.6.0/24、手機 192.168.1.148。
# 換成你的位址後，用同資料夾的 ip_complement.py 重新產生 IPv4 那幾行：
# $block below was generated for the example values. Regenerate the IPv4 lines for yours:
#   python3 ip_complement.py 127.0.0.0/8 192.168.6.0/24 192.168.1.148
#
# 執行（系統管理員的 PowerShell）/ Run in an elevated PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\fw-obs-websocket-4455.ps1
# 移除這條規則 / Remove the rule:
#   Remove-NetFirewallRule -DisplayName "OBS WebSocket 4455 allowlist"

$ErrorActionPreference = 'Stop'
$name = 'OBS WebSocket 4455 allowlist'

# IPv4：允許清單以外的範圍（ip_complement.py 的輸出）
# IPv6：只留 ::1；IPv4 對映位址（::ffff:a.b.c.d）交給 IPv4 的範圍處理
$block = @(
    '0.0.0.0-126.255.255.255',
    '128.0.0.0-192.168.1.147',
    '192.168.1.149-192.168.5.255',
    '192.168.7.0-255.255.255.255',
    '::2-::fffe:ffff:ffff',
    '::1:0:0:0-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'
)

$old = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
if ($old) { $old | Remove-NetFirewallRule; Write-Host 'Removed the old rule with the same name / 已移除舊的同名規則' }

New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Block -Protocol TCP -LocalPort 4455 `
    -RemoteAddress $block -Profile Any `
    -Description 'obs-websocket 4455: allow localhost, WireGuard subnet and one device only' | Out-Null

Write-Host ''
Write-Host '== Rule / 規則' -ForegroundColor Cyan
$r = Get-NetFirewallRule -DisplayName $name
$r | Format-List DisplayName, Enabled, Direction, Action, Profile
$r | Get-NetFirewallPortFilter | Format-List Protocol, LocalPort
Write-Host 'Blocked sources / 封鎖的來源：'
($r | Get-NetFirewallAddressFilter).RemoteAddress

Write-Host ''
Write-Host '== Firewall profiles must be Enabled / 防火牆設定檔都要是 Enabled' -ForegroundColor Cyan
Get-NetFirewallProfile | Format-Table Name, Enabled -AutoSize
Get-NetConnectionProfile | Format-Table InterfaceAlias, NetworkCategory -AutoSize

Write-Host '== localhost -> 4455 (NOALBS uses this) / 本機連 4455' -ForegroundColor Cyan
$t = Test-NetConnection -ComputerName localhost -Port 4455 -WarningAction SilentlyContinue
if ($t.TcpTestSucceeded) { Write-Host 'OK: NOALBS is not affected / 本機連得上，NOALBS 不受影響' -ForegroundColor Green }
else { Write-Host 'Failed: make sure OBS is running; if it still fails, remove the rule (see top of file) / 連不上：先確認 OBS 有開，還是不行就移除規則' -ForegroundColor Yellow }
