# 設定值

每台主機只有一個設定檔 `/opt/stacks/irl.env`（範本：`pi/.env.example`、`vps/.env.example`），權限 600，每個服務資料夾裡的 `.env` 連到它。**填好的檔案絕對不要 commit。**

產生隨機值（在自己的終端機執行，不要貼到別的地方）：

| 用途 | 指令 |
|---|---|
| 密碼、帳號 | `python3 -c 'import secrets; print(secrets.token_urlsafe(24))'` |
| 長 token | `python3 -c 'import secrets; print(secrets.token_hex(32))'` |

## irl.env

| 名稱 | 哪個 .env | 說明 | 範例 | 必填 | 怎麼產生 |
|---|---|---|---|---|---|
| `DOMAIN` | Pi、VPS | 你的網域（Cloudflare 上的 zone）。會用到 `srt.`、`hub.`、`gps.` 三個子網域 | `example.com` | 是 | 你的網域 |
| `CF_ZONE` | Pi | Cloudflare 的 zone 名稱，跟 `DOMAIN` 不同時才填（`set-token.py` 用） | `example.com` | 否 | — |
| `PI_IP` | Pi、VPS | Pi 的區網 IP。浮層、閘道、NOALBS 都用它 | `192.168.1.10` | 是 | 路由器上的 DHCP 保留 |
| `LAN_CIDR` | Pi | 家裡區網的網段：可以讀 Pi 的 MediaMTX、浮層和閘道 | `192.168.1.0/24` | 是 | 路由器設定 |
| `DNS_RESOLVER` | Pi | overlay 的 nginx 用來解析 `hub.<DOMAIN>` 的 DNS 伺服器 | `192.168.1.1` | 是 | 路由器或區網裡的 DNS |
| `VPS_PUBLIC_IP` | Pi、VPS | VPS 的公網 IPv4。`srt.<DOMAIN>` 平常指向它；OBS 也直接連它 | `203.0.113.10` | 是 | 主機商的後台 |
| `HOME_WAN2_IP` | Pi | 家裡固定 IP 那條線的公網 IPv4。VPS 掛掉時 `srt.<DOMAIN>` 改指到這裡 | `198.51.100.20` | 要自動切換就必填 | 網路業者 |
| `VPS_ELSEWHERE_URL` | Pi | 放在 VPS 上、經過 Cloudflare Tunnel、正常時回 200 的網址。自動切換用它分辨是 VPS 壞了，還是只有家裡到 VPS 的線路不通 | `https://status.example.com/healthz` | 否 | Cloudflare 的 Tunnel 設定 |
| `OBS_PC_IP` | Pi | 只給記錄工具用：在 log 裡標成「OBS電腦」 | `192.168.1.20` | 否 | — |
| `WG_CIDR` | Pi | 只給記錄工具用：手機 WireGuard 的網段 | `10.6.0.0/24` | 否 | — |
| `PUBLISH_USER_HASH` | Pi | 推流帳號的雜湊：base64(SHA-256(帳號))，不含 `sha256:` | — | 是 | `tools/set-publish-secrets.py` |
| `PUBLISH_PASSWORD_HASH` | Pi | 推流密碼的雜湊，格式同上 | — | 是 | `tools/set-publish-secrets.py` |
| `PUBLISH_PASSPHRASE` | Pi | 推流 passphrase 的明文（MediaMTX 需要明文），跟 VPS 同一把 | — | 是 | `tools/set-publish-secrets.py`（值來自 VPS 的交接資料） |
| `PUB_USER`、`PUB_PASS` | Pi | gps 的 `POST /pub` 的帳密（手機經 WireGuard 直接送到 Pi 時用） | — | 建議 | 隨機值 |
| `READ_TOKEN` | Pi | `/gps`、`/map` 的額外權杖（`?t=`）。設了的話，浮層 `irl-telemetry.html` 和 `map/gps-map.js` 開頭的 `token:` 也要填同一個值 | — | 否（建議留空：只給區網已經是一道門） | 隨機值 |
| `POS_TOKEN` | Pi | `/pos` 的 Bearer token；留空就關閉 `/pos` | — | 否 | 長 token |
| `PRIVACY_ZONES` | Pi | 隱私區：`緯度,經度,半徑公尺;…`，格式見 `pi/gps/README.md` | `25.0478,121.5170,600` | 建議 | 自己選，圓心偏開家門口 |
| `TZ_OFFSET_HOURS` | Pi | 「今日距離」在 UTC+N 的午夜歸零；留空 = 8 | `8` | 否 | — |
| `TUNNEL_TOKEN` | VPS | Cloudflare Tunnel 的 token（管理用的 SSH） | — | 用 Tunnel 才要 | Zero Trust → Networks → Tunnels |

## 其他放秘密或設定的地方

這些都不在 repo 裡，只在各台主機上。

| 檔案 | 主機 | 內容 | 權限 | 怎麼產生 |
|---|---|---|---|---|
| `/opt/stacks/mediamtx/mediamtx.yml` | VPS | 三組帳密的雜湊、兩把 passphrase | 600，65534 | `vps/mediamtx/setup.sh` |
| `/opt/stacks/mediamtx/secrets/handoff.env` | VPS | 交接用的明文，印完就刪掉 | 600，root | `setup.sh`；用 `handoff-once.sh` 印一次 |
| `/opt/stacks/mediamtx/secrets/mtx-api-basic` | VPS | Caddy 呼叫 MediaMTX API 的 Basic auth | 600，root | `setup.sh` |
| `/opt/stacks/caddy/mtls/ca.crt` | VPS | 私有 CA 的憑證（不是秘密，但只信任它） | 644 | Pi 上產生（setup 3.3） |
| `/opt/stacks/caddy/gps-pub-auth.caddy` | VPS | OwnTracks 帳密的 bcrypt 雜湊 | 600，root | Pi 的 `gps/setup-vps.sh` |
| `/opt/stacks/mediamtx/mediamtx.yml` | Pi | 推流帳密的雜湊、推流 passphrase | 600，65534 | `tools/render.py` |
| `~/.config/irl-hub-ca/` | Pi | 私有 CA：`ca.key` 是整套最重要的秘密 | 資料夾 700，`ca.key` 600 | setup 3.3 |
| `/opt/stacks/overlay/mtls/`、`/opt/stacks/gps/mtls/` | Pi | 用戶端憑證和私鑰 | 私鑰 640，root:irlcert | setup 3.3；之後自動換新 |
| `/opt/stacks/gps/secrets/` | Pi | OwnTracks 的交接檔（印完就刪）和 bcrypt 檔 | 600，root | `gps/setup-vps.sh` |
| `/opt/stacks/srt-failover/cf-token` | Pi | Cloudflare API token | 600，10103 | `srt-failover/set-token.py` |
| `/opt/stacks/srt-failover/zone-id` | Pi | Cloudflare 的 Zone ID（不是秘密） | 644 | `set-token.py` |
| `/etc/irl-alerts/kuma-push-cf-token` | Pi | Uptime Kuma Push 監控的 token | 600，root | `irl-kuma-push-set` |
| `/etc/default/irl-cert-renew` | Pi | `HUB` 等設定（沒有秘密） | 644 | `pi/cert-renew/irl-cert-renew.default.example` |
| `~/.config/cf-ssh-proxy.env` | Pi | Cloudflare Access service token（兩行） | 600 | 手動（setup 1.4、3.12） |

PC 和手機用的代號（`<READ_USER>`、`<OBS_WEBSOCKET_PASSWORD>` 等）見 [pc/README.md](../pc/README.md)。

## 容器的使用者和群組

| uid / gid | 用在 | 說明 |
|---|---|---|
| 65534 | MediaMTX（Pi、VPS）、gps-relay | 非 root；`mediamtx.yml` 的擁有者 |
| 101 | overlay（nginx-unprivileged） | 映像本身的使用者；`html/` 底下要 644/755 |
| 10101 | 群組 `irlcert` | overlay 和 gps 用 `group_add` 讀 mTLS 私鑰 |
| 10102 | gps | `gps/data` 的擁有者（700） |
| 10103 | srt-failover | `cf-token`、`state/` 的擁有者 |
