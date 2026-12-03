# 日常操作

## 開播前

1. **PC**：先開 OBS，再開 NOALBS。剛才有測試推流的話，**先重開 OBS**：網路來源停頓過一次之後，OBS 的音訊緩衝會卡在 960 ms，要重開才會降回來（見 [latency.md](latency.md)）。
2. **手機**：OwnTracks 用「VPS」那組設定；WireGuard 關掉或只路由家裡的網段；Moblin 開始推流。
3. **確認**：
   - OBS 的 IRL 場景有畫面，浮層有數字、地圖有位置。
   - 在聊天室打 `!b`，NOALBS 回報碼率。
   - Pi 上 `/opt/stacks/srt-failover/srtctl status` 顯示指向 VPS、自動模式。
4. **開播**：在 OBS 按開始串流，或在聊天室打 `!start`。
5. 收播後停掉 Moblin。NOALBS 在 BRB 連續 30 分鐘也會自動停播。

常用的狀態查詢：

| 想知道 | 指令或網址 |
|---|---|
| VPS 有沒有在收流、碼率 | `curl -s http://<PI_IP>:8096/v3/paths/get/irl` |
| Pi 有沒有在收流 | `curl -s http://<PI_IP>:8097/v3/paths/get/irl` |
| 現在 `srt.<DOMAIN>` 指向哪裡 | `srtctl status` |
| 憑證和 token 的到期日 | `sudo irl-cert-renew --check` |
| 所有服務 | Uptime Kuma：`http://<PI_IP>:3001` |

## 出狀況怎麼辦

| 狀況 | 會看到什麼 | 怎麼做 |
|---|---|---|
| 5G 訊號差 | lowB、BRB 來回跳 | 不用處理。連續在 BRB 30 分鐘，NOALBS 會自動停播 |
| VPS 掛了 | BRB，監控寄信 | 自動處理：約 24 秒內 DNS 改指到家裡。大約 2 分鐘還沒畫面，就在 Moblin 按停止再按開始。VPS 恢復 10 分鐘後會自動切回，重新開播後才會回到 VPS |
| Pi 卡死 | BRB，浮層消失 | 硬體 watchdog 會自動重開，1–2 分鐘內恢復 |
| Pi 壞了，或 Docker 卡住 | 一直停在 BRB，其實 VPS 的畫面還在 | 在聊天室打 `!noalbs stop`，再打 `!ss IRL`。Pi 恢復後打 `!noalbs start`。SD 卡壞了就換備用卡 |
| PC 重開機或當機 | 直播中斷 | 用遠端桌面登入 → 開 OBS 和 NOALBS → 開始串流，或在聊天室打 `!start` |
| 家裡停電或斷網 | 全部斷線 | 手機改用直推 Twitch 的備用設定（沒有場景和浮層）。家裡恢復後先停掉直推，再從家裡開播 |
| 在飯店 | — | 用 Mac 的 OBS 推 SRT 到 VPS，見 `pc/README.md` |
| 停頓變多，想查原因 | — | 開播前開每秒記錄，收播後拿去對照 OBS 的 log |

**每秒記錄**（在 Pi 上）：
```
/opt/stacks/srt-failover/tools/srt-stats-log.py start      # 開播前；收播 10 分鐘後自己停
/opt/stacks/srt-failover/tools/srt-stats-log.py summary --at "<OBS 停頓的時間>"
```
紀錄只存標籤（VPS、家WAN2、手機#n…），不存 IP。`--at`、`--pc-offset` 的用法見程式開頭的說明。

**手動切換**（例如要維修 Pi 的 MediaMTX，或想先測家裡那條路）：
```
srtctl force-vps      # 或 force-home
srtctl auto           # 用完一定要切回自動模式：強制模式重開機後仍然有效
```

## 還原

| 要還原的 | 做法 |
|---|---|
| 設定檔 | `tools/render.py --force` 換掉檔案前會留一份 `檔名.bak-時間`。複製回去，再到那個資料夾 `docker compose up -d` |
| 映像 | 把 `compose.yaml` 的 `image:` 改回原本的 `tag@sha256:…`，再 `docker compose up -d` |
| 整個版本 | 在 repo 裡 `git checkout <之前的 tag 或 commit>`，再用 `tools/render.py --force` 重裝那個資料夾 |
| DNS 指向 | `srtctl force-vps` 或 `force-home`，之後 `srtctl auto` |
| VPS 防火牆 | 只在主機商的主控台裡做：`sudo nft destroy table inet ssh_allowlist`（拿掉 SSH 白名單）或 `sudo nft destroy table inet host_firewall`；要重開機後也不載入，再 `systemctl disable` 對應的服務 |

`irl.env` 和 `~/.config/irl-hub-ca` 不在 repo 裡：請另外加密備份，並準備一張複製好的備用 SD 卡。

## 更新映像

- **不要用 `latest`**。每個映像都寫成 `名稱:版本@sha256:…`，digest 用**多架構的 index digest**（Pi 是 arm64、VPS 通常是 amd64，同一個 digest 兩邊都能用）：
  ```
  docker buildx imagetools inspect bluenviron/mediamtx:<新版本>
  ```
  取最上面那行 `Digest:`（MediaType 是 `…image.index…` 或 `…manifest.list…`），不要取下面 `Platform: linux/arm64` 那幾行的 digest。
- 改好 `compose.yaml` 的 `image:` 之後：`docker compose pull && docker compose up -d`，再看 `docker logs` 和 Uptime Kuma。
- MediaMTX 在 VPS 和 Pi 上要用同一個版本。
- 自己 build 的映像（gps）：Dockerfile 的基底映像一樣用 digest 釘住；更新後 `docker compose up -d --build`。
- 改了 repo 裡的檔案，推上 GitHub 之前先跑 `tools/check-public.sh`。

## 憑證

- **用戶端憑證**（pi-hub-client、pi-gps）：`irl-cert-renew.timer` 每天 04:30 左右檢查，到期前 10 天內才換。有人在推流時，換 pi-gps 會清掉地圖軌跡，所以先不換、隔天再試（剩不到 1 天就不等了）。log：`journalctl -u irl-cert-renew`；要立刻換：`sudo irl-cert-renew --force pi-gps`。
- **CA**（10 年）：剩不到 365 天時，每天的 log 都會提醒。換 CA 要手動：照 setup 3.3 產生新的 CA 和兩張用戶端憑證 → 把新的 `ca.crt` 放到 VPS 的 `/opt/stacks/caddy/mtls/ca.crt` → `docker compose restart`（Caddy）→ 換掉 Pi 上的兩張憑證，`docker compose up -d --force-recreate`（overlay、gps）。

## 換秘密

| 秘密 | 做法 |
|---|---|
| MediaMTX 帳密和 passphrase | VPS：`sudo sh setup.sh --new` → `docker compose restart` → Caddy 也 `restart` → `sudo ./handoff-once.sh`。然後更新 Moblin、OBS，以及 Pi（`tools/set-publish-secrets.py`、`sudo tools/render.py --force`、重啟 Pi 的 MediaMTX） |
| OwnTracks 帳密 | Pi：`sudo sh setup-vps.sh --new` → 把新的 `gps-pub-auth.caddy` 放到 VPS → 重啟 Caddy → `sudo ./handoff-once.sh` → 手機點新的設定連結 |
| Cloudflare API token | 在 Cloudflare 把 token「Roll」或建一把新的 → Pi：`sudo /opt/stacks/srt-failover/set-token.py` |
| Tunnel token | Zero Trust 裡重新產生 → 改 VPS 的 `TUNNEL_TOKEN` → `docker compose up -d` |
| 懷疑外洩 | 立刻換掉，見 [SECURITY.md](../SECURITY.md) |
