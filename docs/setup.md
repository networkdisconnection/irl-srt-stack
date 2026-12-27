# 架設步驟

順序：**Cloudflare → VPS → Pi → 路由器 → PC → 手機**，最後做一次整體測試。每一步都有「確認」，沒過就先別往下做。

文件裡的範例值（換成你自己的）：

| 範例 | 代表 |
|---|---|
| `example.com` | 你的網域（`DOMAIN`） |
| `203.0.113.10` | VPS 的公網 IP（`VPS_PUBLIC_IP`） |
| `198.51.100.20` | 家裡固定 IP 那條線（`HOME_WAN2_IP`） |
| `192.168.1.10` | Pi（`PI_IP`），區網是 `192.168.1.0/24`（`LAN_CIDR`） |
| `192.168.1.20` | 跑 OBS 的 PC（`OBS_PC_IP`） |

每個值的說明見 [configuration.md](configuration.md)。

## 0. 共通做法

- 兩台主機都把這個 repo 放在 `~/irl-srt-stack`：`git clone <這個 repo 的網址> ~/irl-srt-stack`。下面的指令都在這個資料夾裡執行，除非另外寫了 `cd`。
- 服務都放在 `/opt/stacks/<名稱>`。每台主機只有一個設定檔 `/opt/stacks/irl.env`（權限 600）。compose 或腳本要讀設定的服務資料夾裡，`.env` 是連到它的捷徑：`ln -s ../irl.env /opt/stacks/<名稱>/.env`（下面的步驟會寫出來）。
- `tools/render.py` 把 repo 裡的一個資料夾裝到 `/opt/stacks/<名稱>`，同時用 `irl.env` 的值填好 `*.template`。先加 `--dry-run` 看它會寫哪些檔案；已經存在、內容會變的檔案，要加 `--force` 才會換（舊的會留一份 `.bak-時間`）。它不會印出任何值。
- 要產生隨機密碼或 token，在自己的終端機執行（不要貼到聊天或文件裡）：
  ```
  python3 -c 'import secrets; print(secrets.token_urlsafe(24))'
  ```

## 1. Cloudflare

### 1.1 網域
把網域加到 Cloudflare，照它的說明把網域的 nameserver 改成 Cloudflare 的。

### 1.2 DNS 記錄
三筆都設 **DNS only**（灰色雲朵）：

| 名稱 | 類型 | 內容 | TTL |
|---|---|---|---|
| `srt` | A | `203.0.113.10` | 1 分鐘 |
| `hub` | A | `203.0.113.10` | 自動 |
| `gps` | A | `203.0.113.10` | 自動 |

- `srt`：SRT 是 UDP，Cloudflare 的代理不轉送；TTL 1 分鐘，切換時手機才會很快查到新的 IP。
- `hub`：要做 mTLS，Caddy 必須直接看到 Pi 的用戶端憑證。
- `gps`：Caddy 自己申請憑證（TLS-ALPN，不開 80 埠）。

**確認**：`dig +short srt.example.com` 回 `203.0.113.10`。

### 1.3 API token（給自動切換用）
1. 右上角頭像 → My Profile → API Tokens → Create Token → 範本 **Edit zone DNS**。
2. Zone Resources：Include → Specific zone → 你的網域。到期日可以不設；有設的話，用 3.11 的提醒。
3. 建立後複製 token（只會顯示一次），3.9 會用到。
4. 另外記下 **Zone ID**：網域的 Overview 頁面右側「API」那一欄。它不是秘密。

### 1.4 Tunnel 和 Access（管理用的 SSH，建議做）
1. Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared。取名後，從安裝指令裡複製 `--token` 後面那一串，就是 VPS 的 `TUNNEL_TOKEN`。Public hostname 等 2.6 再設。
2. Zero Trust → Access → Applications → Add an application → Self-hosted。網域填 `ssh.example.com`；Policy：Action 選 Allow，Include → Emails → 你的 Email。
3. 要讓 Pi 自動登入 VPS 的話（3.12）：Access → Service Auth → Create Service Token，複製 Client ID 和 Client Secret（只顯示一次）。再到上面那個應用程式加一條 Policy：Action 選 **Service Auth**，Include → Service Token → 選這把。

## 2. VPS

### 2.1 基本
- 裝 Docker Engine 和 compose 外掛（照 Docker 官方文件）。
- 用一個有 sudo 權限的使用者、用 SSH 金鑰登入。
- `git clone <這個 repo 的網址> ~/irl-srt-stack`，再 `sudo mkdir -p /opt/stacks`。

### 2.2 設定檔
```
sudo install -m 600 vps/.env.example /opt/stacks/irl.env
sudo nano /opt/stacks/irl.env      # 填 DOMAIN、VPS_PUBLIC_IP、PI_IP、TUNNEL_TOKEN
```
**確認**：`sudo stat -c '%a %U' /opt/stacks/irl.env` 回 `600 root`。

### 2.3 防火牆和 SSH
> [!CAUTION]
> 這一步可能把自己鎖在外面。先確認你現在連線的 IP 屬於下面允許的國家，並保留目前的 SSH 視窗；萬一進不去，用雲端主機商網頁上的主控台改回來。

```
cd vps/firewall
python3 make-country-set.py --country TW -o country-v4.nft    # 換成你所在的國家；可以加好幾個 --country
sudo install -d -m 755 /etc/host-firewall /etc/ssh-allowlist
sudo install -m 644 host-firewall.nft /etc/host-firewall/
sudo install -m 644 ssh-allowlist.nft country-v4.nft /etc/ssh-allowlist/
sudo nft -c -f /etc/host-firewall/host-firewall.nft && sudo nft -c -f /etc/ssh-allowlist/ssh-allowlist.nft && echo 語法正確
sudo install -m 644 host-firewall.service ssh-allowlist.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now host-firewall ssh-allowlist
cd ../..
```
- 入站只放行 22/tcp、443/tcp、8890/udp（另外還有限速的 ping、DHCP 回應，和 IPv6 找鄰居用的封包）；22/tcp 再由 `ssh-allowlist` 限制成允許的國家和 Cloudflare Tunnel。
- 臨時從別的地方連：`sudo nft add element inet ssh_allowlist extra_v4 { 203.0.113.7 timeout 12h }`。
- **不要啟用 `nftables.service`**：它的設定檔開頭是 `flush ruleset`，會清掉 Docker 的規則。

SSH 只准用金鑰（先確認你的金鑰登入沒問題）：
```
sudo install -m 644 vps/sshd/10-hardening.conf /etc/ssh/sshd_config.d/
sudo sshd -t && sudo systemctl reload ssh
```
**確認**：另開一個 SSH 視窗連得上；`sudo sshd -T | grep -E '^(passwordauthentication|permitrootlogin)'` 回 `no` 和 `prohibit-password`。

### 2.4 MediaMTX（收流）
```
sudo python3 tools/render.py /opt/stacks/irl.env vps/mediamtx /opt/stacks/mediamtx
sudo ln -s ../irl.env /opt/stacks/mediamtx/.env
cd /opt/stacks/mediamtx
sudo sh setup.sh
sudo docker compose up -d
```
`setup.sh` 產生三組帳密（推流 `moblin`、讀取 `obs`、API `api`）和兩把 passphrase。設定檔裡只存雜湊和 passphrase；要交接的明文暫存在 `secrets/handoff.env`。

在互動式的 SSH 視窗裡把交接資料印出來，存進密碼管理器（**只能印一次**）：
```
sudo ./handoff-once.sh
```
它會印出 Moblin 的推流網址、OBS 的讀取網址和 NOALBS 的伺服器設定。對照 `pc/README.md` 的代號：

| 交接資料 | 代號 |
|---|---|
| 推流帳號 `moblin`、推流密碼、推流 passphrase | `<PUBLISH_USER>`、`<PUBLISH_PASSWORD>`、`<PUBLISH_PASSPHRASE>` |
| 讀取帳號 `obs`、讀取密碼、讀取 passphrase | `<READ_USER>`、`<READ_PASSWORD>`、`<READ_PASSPHRASE>` |

**確認**：`sudo docker logs mediamtx 2>&1 | grep 'SRT] started with listener'` 有一行（`… on :8890 (UDP/SRT)`）。

### 2.5 gps-relay（GPS 暫存）
```
cd ~/irl-srt-stack
sudo python3 tools/render.py /opt/stacks/irl.env vps/gps-relay /opt/stacks/gps-relay
cd /opt/stacks/gps-relay && sudo docker compose up -d
```
**確認**：`curl -s http://127.0.0.1:9180/health` 回 `{"ok": true, …}`。

### 2.6 cloudflared（管理用的 SSH）
```
cd ~/irl-srt-stack
sudo python3 tools/render.py /opt/stacks/irl.env vps/cloudflared /opt/stacks/cloudflared
sudo ln -s ../irl.env /opt/stacks/cloudflared/.env
cd /opt/stacks/cloudflared && sudo docker compose up -d
sudo docker network inspect proxy_net --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
```
回到 Cloudflare 的通道 → Public Hostname → Add：Subdomain `ssh`、Domain 選你的網域、Service 類型 `SSH`、URL 填 `<上面那個閘道 IP>:22`（容器裡的 localhost 是容器自己，不是主機）。

**確認**：`sudo docker logs cloudflared 2>&1 | grep -c 'Registered tunnel connection'` 大於 0。

### 2.7 Caddy（hub 和 gps）
Caddy 需要兩個在 Pi 上產生的檔案：私有 CA 的憑證（3.3）和 OwnTracks 的 bcrypt 檔（3.4）。先把設定裝好，**等 3.4 做完再回來啟動**。
```
cd ~/irl-srt-stack
sudo python3 tools/render.py /opt/stacks/irl.env vps/caddy /opt/stacks/caddy
sudo install -d -m 755 /opt/stacks/caddy/mtls
```
拿到兩個檔案之後（做法見 3.5）：
```
cd /opt/stacks/caddy && sudo docker compose up -d
```
**確認**：
- `curl -s -o /dev/null -w '%{http_code}\n' -X POST https://gps.example.com/pub` 回 `401`（要帳密）。
- `curl -s https://hub.example.com/health` 失敗（TLS 握手被拒）：沒有用戶端憑證就連不上，這是對的。

## 3. Pi

### 3.1 基本
- 64 位元 Raspberry Pi OS，裝 Docker Engine 和 compose 外掛；把目前的使用者加進 `docker` 群組。
- 在路由器上幫 Pi 固定區網 IP（DHCP 保留）。
- `git clone <這個 repo 的網址> ~/irl-srt-stack`
- `sudo install -d -o $USER -g $USER /opt/stacks`
- 硬體 watchdog：`systemctl show -p RuntimeWatchdogUSec` 不是 0 就好（Raspberry Pi OS 預設 1 分鐘）。是 0 的話，在 `/etc/systemd/system.conf` 設 `RuntimeWatchdogSec=1min` 再重開機。

### 3.2 設定檔
```
install -m 600 pi/.env.example /opt/stacks/irl.env
nano /opt/stacks/irl.env
```
這一步先填：`DOMAIN`、`PI_IP`、`LAN_CIDR`、`DNS_RESOLVER`、`VPS_PUBLIC_IP`、`HOME_WAN2_IP`、`PUB_USER`、`PUB_PASS`（自己產生）、`PRIVACY_ZONES`，要用 `/pos` 的話再填 `POS_TOKEN`。`PUBLISH_*` 三個值在 3.6 用工具填。

### 3.3 私有 CA 和用戶端憑證（mTLS）
```
sudo groupadd -g 10101 irlcert
install -d -m 700 ~/.config/irl-hub-ca
cp pi/cert-renew/ca/ca.cnf pi/cert-renew/ca/client.ext ~/.config/irl-hub-ca/
cd ~/.config/irl-hub-ca
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out ca.key && chmod 600 ca.key
openssl req -x509 -new -key ca.key -config ca.cnf -days 3650 -sha256 -out ca.crt
for n in pi-hub-client pi-gps; do
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out $n.key
  openssl req -new -key $n.key -subj "/CN=$n" -out $n.csr
  openssl x509 -req -in $n.csr -CA ca.crt -CAkey ca.key -set_serial 0x$(openssl rand -hex 16) \
    -days 730 -sha256 -extfile client.ext -out $n.crt
done
sudo install -d -m 755 /opt/stacks/overlay/mtls /opt/stacks/gps/mtls
sudo install -m 644 pi-hub-client.crt /opt/stacks/overlay/mtls/
sudo install -m 640 -o root -g irlcert pi-hub-client.key /opt/stacks/overlay/mtls/
sudo install -m 644 pi-gps.crt /opt/stacks/gps/mtls/
sudo install -m 640 -o root -g irlcert pi-gps.key /opt/stacks/gps/mtls/
shred -u pi-hub-client.key pi-gps.key && rm pi-hub-client.csr pi-gps.csr
cd ~/irl-srt-stack
```
- CA 的私鑰 `ca.key` 只留在 Pi 的 `~/.config/irl-hub-ca`，自動換憑證（3.10）會用到。備份它，但絕對不要放進 git。
- 兩張用戶端憑證有效 730 天，到期前 10 天由 3.10 自動換新。

**確認**：`openssl verify -CAfile ~/.config/irl-hub-ca/ca.crt ~/.config/irl-hub-ca/pi-gps.crt` 回 `OK`。

### 3.4 OwnTracks 送到 VPS 用的帳密
```
python3 tools/render.py /opt/stacks/irl.env pi/gps /opt/stacks/gps
ln -s ../irl.env /opt/stacks/gps/.env
cd /opt/stacks/gps && sudo sh setup-vps.sh && cd ~/irl-srt-stack
```
產生 `secrets/vps-owntracks.env`（明文，交接用，3.8 印一次）和 `secrets/gps-pub-auth.caddy`（只有 bcrypt 雜湊，給 VPS 的 Caddy）。

### 3.5 把兩個檔案放到 VPS，啟動 Caddy
從 Pi 複製（`<VPS 使用者>` 換成你在 VPS 上的帳號）：
```
scp ~/.config/irl-hub-ca/ca.crt <VPS 使用者>@203.0.113.10:/tmp/irl-ca.crt
sudo cat /opt/stacks/gps/secrets/gps-pub-auth.caddy | ssh <VPS 使用者>@203.0.113.10 \
  'sudo sh -c "umask 077; cat > /opt/stacks/caddy/gps-pub-auth.caddy"'
ssh <VPS 使用者>@203.0.113.10 'sudo install -m 644 /tmp/irl-ca.crt /opt/stacks/caddy/mtls/ca.crt && rm /tmp/irl-ca.crt'
```
然後回到 2.7 啟動 Caddy，做完 2.7 的確認。

**確認**（在 Pi 上）：
```
sudo curl -s --cert /opt/stacks/gps/mtls/pi-gps.crt --key /opt/stacks/gps/mtls/pi-gps.key https://hub.example.com/health
```
回 `{"ok": true, …}`：mTLS 和 GPS 暫存服務都通了。

### 3.6 MediaMTX（備援收流）
用 2.4 交接的推流密碼和推流 passphrase（隱藏輸入，不會顯示）：
```
python3 tools/set-publish-secrets.py /opt/stacks/irl.env
python3 tools/render.py /opt/stacks/irl.env pi/mediamtx /opt/stacks/mediamtx
ln -s ../irl.env /opt/stacks/mediamtx/.env
sudo chown 65534:65534 /opt/stacks/mediamtx/mediamtx.yml      # 容器的使用者；檔案是 600
cd /opt/stacks/mediamtx && docker compose up -d && cd ~/irl-srt-stack
```
以後要重新產生 `mediamtx.yml`，用 `sudo python3 tools/render.py --force …`（舊檔的擁有者和權限會保留）。

**確認**：`docker logs mediamtx 2>&1 | grep 'SRT] started with listener'` 有一行（`… on :8890 (UDP/SRT)`）。

### 3.7 overlay（浮層和閘道）
```
python3 tools/render.py /opt/stacks/irl.env pi/overlay /opt/stacks/overlay
ln -s ../irl.env /opt/stacks/overlay/.env
cd /opt/stacks/overlay && docker compose up -d && cd ~/irl-srt-stack
```
地圖圖資照 [tiles.md](tiles.md) 做，放到 `/opt/stacks/overlay/html/tiles/`。

**確認**：
- `curl -s http://192.168.1.10:8096/health` 回 `ok`：Pi → mTLS → VPS 的 MediaMTX 都通了。
- `curl -s -o /dev/null -w '%{http_code}\n' http://192.168.1.10:8097/obs-delay-overlay.html` 回 `200`。

浮層和閘道只收用 IP 或 `localhost` 開的請求，用名稱開（例如 `http://raspberrypi.local:8097/…`）會回 403。想用自己的名稱，把它加進 `/opt/stacks/overlay/overlay.conf` 的 `map $host $foreign_name`（例如多一行 `raspberrypi.local 0;`），再執行 `docker compose restart overlay`。

### 3.8 gps（GPS 接收端）
```
cd /opt/stacks/gps
sudo install -d -m 700 -o 10102 -g 10102 data
docker compose up -d --build
cd ~/irl-srt-stack
```
**確認**：`curl -s http://192.168.1.10:8098/health` 回 `{"ok":true}`；`docker logs gps 2>&1 | head` 裡的 `privacy_zones=` 是你設定的個數。

把 OwnTracks 的設定印出來（**只能印一次**，第 6 步在手機上用）：
```
sudo /opt/stacks/gps/handoff-once.sh
```

### 3.9 srt-failover（自動切換）
```
python3 tools/render.py /opt/stacks/irl.env pi/srt-failover /opt/stacks/srt-failover
ln -s ../irl.env /opt/stacks/srt-failover/.env
cd /opt/stacks/srt-failover
sudo install -m 600 -o 10103 -g 10103 /dev/null cf-token
sudo install -d -m 700 -o 10103 -g 10103 state
sudo ./set-token.py            # 貼上 1.3 的 token（隱藏輸入）；第一次會問 Zone ID
docker compose up -d
./srtctl status
cd ~/irl-srt-stack
```
`set-token.py` 會先向 Cloudflare 確認 token 有效、而且讀得到 `srt.<DOMAIN>`，兩項都過才寫入。

**確認**：`./srtctl status` 顯示指向 VPS、VPS 和家裡都正常、模式是自動。

### 3.10 自動換憑證
```
sudo install -m 755 pi/cert-renew/irl-cert-renew /usr/local/sbin/
sudo install -m 644 pi/cert-renew/irl-cert-renew.default.example /etc/default/irl-cert-renew
sudo nano /etc/default/irl-cert-renew    # HUB=hub.example.com；CA 不在 /home/admin/.config/irl-hub-ca 就設 CA_DIR
sudo install -m 644 pi/systemd/irl-cert-renew.service pi/systemd/irl-cert-renew.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now irl-cert-renew.timer
```
**確認**：`sudo irl-cert-renew --check` 列出兩張憑證和 CA 的到期日。

### 3.11 監控（Uptime Kuma）
```
python3 tools/render.py /opt/stacks/irl.env pi/uptime-kuma /opt/stacks/uptime-kuma
cd /opt/stacks/uptime-kuma && docker compose up -d && cd ~/irl-srt-stack
```
打開 `http://192.168.1.10:3001` 建管理員帳號，設定 Email 通知，再加這幾個監控：

| 監控 | 類型 | 目標 |
|---|---|---|
| VPS 收流 | HTTP(s) - Keyword | `http://192.168.1.10:8096/health`，關鍵字 `ok` |
| GPS 接收端 | HTTP(s) | `http://192.168.1.10:8098/health` |
| 容器 | Docker Container | `mediamtx`、`overlay`、`gps`、`srt-failover` |

Cloudflare token 有設到期日的話，加上到期提醒：
1. 在 Kuma 加一個 **Push** 監控（心跳間隔 1 天，再加幾小時的寬限）。
2. 安裝並存入 push token：
   ```
   sudo install -m 755 pi/alerts/irl-cf-token-watch pi/alerts/irl-kuma-push-set /usr/local/sbin/
   sudo irl-kuma-push-set          # 貼上 Push 監控的網址（隱藏輸入）
   sudo install -m 644 pi/systemd/irl-cf-token-watch.service pi/systemd/irl-cf-token-watch.timer /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now irl-cf-token-watch.timer
   ```
3. **確認**：`sudo irl-cf-token-watch --test-down` 之後收得到 Email。

### 3.12 選用：從 Pi 管理 VPS（Cloudflare Access）
```
sudo apt install cloudflared          # 先照 Cloudflare 的說明加它的 apt 套件庫
sudo install -m 755 pi/tools/cf-ssh-proxy /usr/local/bin/
install -m 600 /dev/null ~/.config/cf-ssh-proxy.env
nano ~/.config/cf-ssh-proxy.env       # 兩行：TUNNEL_SERVICE_TOKEN_ID=… 和 TUNNEL_SERVICE_TOKEN_SECRET=…（1.4 的第 3 步）
```
`~/.ssh/config` 加上：
```
Host vps
    HostName ssh.example.com
    User <VPS 使用者>
    IdentityFile ~/.ssh/<你的 VPS 金鑰>
    ProxyCommand /usr/local/bin/cf-ssh-proxy %h
```
**確認**：`ssh vps true` 不用輸入任何東西就結束。

## 4. 路由器
- Pi 的區網 IP 要固定（3.1）。
- 家裡固定 IP 的那條線（WAN2）：把 **UDP 8890** 轉發到 `192.168.1.10:8890`（Pi 的 MediaMTX）。只有 VPS 掛掉時才會用到。
- 手機用 WireGuard 回家的話，推流時要關掉，或設成只路由家裡的網段。開全通道的話，切到家裡時會連不上。

**確認**：做完第 6 步再測（7.2）。

## 5. PC（Windows、OBS、NOALBS）
照 [pc/README.md](../pc/README.md)：
1. OBS 匯入 `pc/obs/scene-collection.example.json`，把代號換成 2.4 交接的讀取網址和 `192.168.1.10`。
2. NOALBS：`config.example.json` 和 `.env.example` 複製成 `config.json`、`.env`，填好代號。
3. Windows 防火牆：用 `pc/windows/fw-obs-websocket-4455.ps1` 限制 obs-websocket 的來源。

**確認**：先開 OBS 再開 NOALBS，NOALBS 的視窗顯示已連上 OBS；手機推流時，OBS 的 VPS-SRT 來源有畫面。

## 6. 手機
- **Moblin**：推流網址用 2.4 交接的那一串（`srt://srt.example.com:8890?streamid=publish:irl:moblin:…&passphrase=…`），SRT 實作選 **Official**，SRT 延遲 2000 ms。其他設定見 `pc/README.md` 的「手機」。
- **OwnTracks**：在 iPhone 上點 3.8 印出的「VPS」設定連結；「Home」連結是 VPS 掛掉、手機經 WireGuard 回家時用的。

**確認**：走動一下，`curl -s http://192.168.1.10:8098/gps` 的 `has_fix` 變成 `true`，地圖浮層出現位置。

## 7. 整體測試

### 7.1 平常的路徑
1. 開 OBS、NOALBS，Moblin 開始推流。
2. `curl -s http://192.168.1.10:8096/v3/paths/get/irl` 的 `ready` 是 `true`。
3. OBS 有畫面，NOALBS 切到 IRL；手機開飛航模式，幾秒後切到 BRB；關掉飛航模式，回到 IRL。

### 7.2 自動切換
1. 在 VPS 上：`sudo docker stop mediamtx`。
2. 大約 24 秒後，Pi 上的 `/opt/stacks/srt-failover/srtctl status` 顯示指向家裡。
3. Moblin 自己重連；大約 2 分鐘還沒畫面，就按停止再按開始。OBS 的下層（Pi）出現畫面。
4. 在 VPS 上：`sudo docker start mediamtx`。10 分鐘後自動改回 VPS，下次重新開播時手機就回到 VPS。

只想測家裡那條路、不想停掉 VPS：`srtctl force-home`，測完一定要 `srtctl auto`。
