# PC 與手機端設定 / PC & phone setup

> **English summary.** This folder holds the Windows side of the stack: an OBS scene collection template, a NOALBS config template and a firewall script for obs-websocket. It also has setup notes for the phone (Moblin, DJI Osmo Pocket 4) and for the hotel fallback (OBS on a Mac). Values in `<ANGLE_BRACKETS>` are placeholders. Replace them with your own values in your local copy, and never commit the filled-in files.

這個資料夾放 Windows 端的設定範本，還有手機和飯店備案的設定說明。`<尖括號>` 是代號，在你自己的電腦上換成真的值。填好的檔案不要 commit。

## 檔案 / Files
| 路徑 | 用途 |
|---|---|
| `obs/scene-collection.example.json` | OBS 場景集合範本：IRL、lowB、BRB、Starting、Ending、Leave，以及兩層 SRT 來源 |
| `noalbs/config.example.json` | NOALBS 設定範本：兩個收流伺服器、切換門檻、聊天室指令 |
| `noalbs/.env.example` | NOALBS 讀寫聊天室用的 Twitch 帳號 |
| `windows/fw-obs-websocket-4455.ps1` | 限制哪些來源可以連 obs-websocket（TCP 4455） |
| `windows/ip_complement.py` | 幫上面那支腳本算出要封鎖的範圍 |
| `tools/delay.html` | 量總延遲用的計時頁（鏡子法） |

## 代號 / Placeholders
| 代號 | 換成 |
|---|---|
| `<PI_IP>` | 樹莓派的區網 IP |
| `<VPS_PUBLIC_IP>` | VPS 的公網 IP。OBS 直接連 IP 而不是網域，這樣切到家裡時，OBS 這一層才不會跟著指到家裡 |
| `<READ_USER>` `<READ_PASSWORD>` `<READ_PASSPHRASE>` | VPS 上 MediaMTX 的讀取帳號、密碼和讀取 passphrase |
| `<PUBLISH_USER>` `<PUBLISH_PASSWORD>` `<PUBLISH_PASSPHRASE>` | 推流帳號、密碼和推流 passphrase（Moblin 用） |
| `<DOMAIN>` | 你的網域 |
| `<OBS_WEBSOCKET_PASSWORD>` | OBS 的 WebSocket 密碼 |
| `<TWITCH_USERNAME>` | 你的 Twitch 帳號 |
| `<STREAMLABS_ALERTBOX_URL>` 等 | 第三方小工具的網址。網址本身就是權杖，請到各自的後台複製 |
| `<PATH_TO>` | 檔案在你電腦上的資料夾 |

## OBS
### 匯入 / Import
1. 「場景集合 → 匯入」，選 `obs/scene-collection.example.json`。
2. 逐一修改有代號的來源：VPS-SRT、SRT、浮層和第三方小工具的瀏覽器來源，以及 Leave 用的轉場影片。
3. 「顯示器擷取」「視窗擷取」的目標已經清空，要用的話再自己選。

### 兩層 SRT 來源 / Two stacked SRT inputs
這是整套切換的核心。

| 來源 | 網址 | 說明 |
|---|---|---|
| VPS-SRT（上層） | `srt://<VPS_PUBLIC_IP>:8890?streamid=read:irl:<READ_USER>:<READ_PASSWORD>&passphrase=<READ_PASSPHRASE>&latency=500000` | 平常的畫面。latency 的單位是微秒，500000 就是 0.5 秒 |
| SRT（下層） | `srt://<PI_IP>:8890?streamid=read:irl` | VPS 掛掉、手機改推到家裡時的畫面。只在區網內，不用 passphrase |

- 兩層放在同一個位置、一樣大小。上層沒畫面時，下層會自動露出來。
- 媒體來源的設定：
  - 重新連線 2 秒、網路緩衝 1 MB、硬體解碼。
  - 不要勾「重新播放」，輸入格式留空。
- `_bg` 場景：把兩層放大填滿畫面，再用縮放濾鏡縮到 64×36，當成模糊背景。

### 場景 / Scenes
| 場景 | 內容 | 誰切換 |
|---|---|---|
| IRL | `_bg` 模糊背景、暗化、兩層 SRT、浮層、第三方小工具、GPS 地圖 | NOALBS（正常狀態） |
| lowB | 巢狀的 IRL，加上左下的警告字 | NOALBS（碼率低於 low 門檻） |
| BRB | 底色、「訊號中斷」字樣、GPS 地圖 | NOALBS（碼率低於 offline 門檻，或沒有推流） |
| Starting / Ending | 開場、結束 | NOALBS 的開台流程 |
| Leave | 離場動畫，用 stinger 轉場 | 手動，在聊天室打 `!leave` |

### 瀏覽器來源（浮層）/ Browser sources
| 來源 | 網址 | 大小 |
|---|---|---|
| 串流狀態 | `http://<PI_IP>:8097/obs-delay-overlay.html` | 600×180 |
| 遙測 | `http://<PI_IP>:8097/irl-telemetry.html` | 980×230（下方有日期時間條；高度 150 會切掉它） |
| GPS地圖 | `http://<PI_IP>:8097/gps-map.html` | 380×300（頁面會填滿來源，要更大就直接加大；網址加 `?zoom=0.5` / `?zoom=-0.5` 整體拉近 / 拉遠） |
| 離場動畫 | `http://<PI_IP>:8097/leave-scene.html` | 1920×1080 |

- 從 OBS 33 起，「本機檔案」模式的頁面連不到區網，所以浮層一律用網址載入。
- 瀏覽器來源的硬體加速要打開，因為地圖用 WebGL。

### 輸出 / Output
- 畫布 1920×1080、60 fps；編碼器 NVENC H.264；色彩格式 NV12、709、Partial。
- 有開 Twitch 的增強型直播（Enhanced Broadcasting）。
- **音訊緩衝**：網路來源只要停頓一次，OBS 就會把音訊緩衝加到 960 ms，而且要重開 OBS 才會降回來，觀眾延遲因此多大約 0.9 秒。測試推流之後要正式開台的話，先重開 OBS。

### WebSocket
- 用 4455 埠，開啟認證。NOALBS 從本機連線；手機上的 Moblin 可以經 WireGuard 遙控 OBS。
- 用 `windows/fw-obs-websocket-4455.ps1` 限制連線來源，做法見下面的「Windows 防火牆」。

## NOALBS
1. 從 NOALBS 的 GitHub Releases 下載 Windows 版並解壓縮（測試過 v2.21）。
2. 把 `config.example.json` 複製成 `config.json`，`.env.example` 複製成 `.env`，再把代號換成你的值。
3. 先開 OBS，再開 `noalbs.exe`。

| 設定 | 值 | 說明 |
|---|---|---|
| `streamServers` | vps-srt（優先 0）、mediamtx-srt（優先 1） | 兩個都由 Pi 上的 overlay 服務提供：`:8096` 經 mTLS 轉到 VPS 的 MediaMTX，`:8097` 轉到 Pi 自己的 MediaMTX |
| `triggers` | low 1200、offline 500（kbps）；rtt 4500、rttOffline 5000（ms） | |
| `switchingScenes` | IRL / lowB / BRB | |
| `onlySwitchWhenStreaming` | true | |
| `optionalOptions.offlineTimeout` | 30 | 在 BRB 連續待 30 分鐘就自動停播 |
| 聊天室別名 | `!ss` = switch、`!b` = bitrate、`!f` = fix、`!leave` 和 `!brb` = 隱私場景 | |

**注意**：兩組 `statsUrl` 都經過 Pi。Pi 掛掉時，NOALBS 讀不到狀態就會切到 BRB，但 OBS 其實還在從 VPS 拉畫面。這時：
1. 在聊天室打 `!noalbs stop`，再打 `!ss IRL`。
2. Pi 恢復後，打 `!noalbs start`。

## Windows 防火牆 / Windows Firewall
- OBS 安裝時會建立一條放行所有來源的規則，而 Windows 防火牆的封鎖規則優先，所以這裡用封鎖規則，把允許清單以外的位址全部擋掉。
- 腳本裡的範例值是：本機、WireGuard `192.168.6.0/24`、手機 `192.168.1.148`。換成你自己的位址：
  1. 執行下面的指令：
     ```
     python3 windows/ip_complement.py 127.0.0.0/8 <WireGuard 網段> <手機 IP>
     ```
  2. 把輸出貼進腳本 `$block` 裡的 IPv4 那幾行。
  3. 用系統管理員身分開 PowerShell，執行腳本。

## 手機 / Phone
### Moblin（推流）
| 設定 | 值 |
|---|---|
| 網址 | `srt://srt.<DOMAIN>:8890?streamid=publish:irl:<PUBLISH_USER>:<PUBLISH_PASSWORD>&passphrase=<PUBLISH_PASSPHRASE>` |
| SRT 實作 | **Official**。只有這個實作會把網址裡的 passphrase 套用到連線上 |
| SRT 延遲 | 2000 ms。5G 的短暫斷線靠它撐過去，不建議調低 |
| 影像 | HEVC 1080p30，最高 4 Mbps，開啟自動調整碼率 |

- `srt.<DOMAIN>` 是一筆只做 DNS（灰雲）的 A 記錄，TTL 60。VPS 掛掉時，Pi 上的 srt-failover 會把它改指到家裡。
- 推流時 WireGuard 要關掉，或設定成只路由家裡的網段。開全通道的話，切到家裡時會連不上。

### DJI Osmo Pocket 4（經 Moblin 轉送）
Pocket 只支援 RTMP，iPhone 也不支援 UVC 外接攝影機，所以做法是：Pocket 推到 iPhone 上 Moblin 內建的 RTMP 伺服器，Moblin 把它當成一個鏡頭重新編碼，再走同一條 SRT 出去。VPS、Pi、OBS 都不用改設定。

1. iPhone 開個人熱點，讓 Pocket 連上。Pocket 的網路設定選固定 IP，不要選 Auto IP。
2. 在 Moblin 新增一個 RTMP 伺服器串流（金鑰自己訂），Latency 設 500 ms。
3. Pocket 的直播選 RTMP，網址填 `rtmp://172.20.10.1:1935/live/<金鑰>`。172.20.10.1 是 iPhone 熱點固定的位址。
4. Moblin 的場景裡，影像來源選 Pocket，麥克風覆寫也選 Pocket。

Pocket 這一段大約會多 1.2 秒延遲（估計值）。

## 飯店：用 Mac 的 OBS 取代手機 / Hotel fallback
1. **先在 Moblin 按停止**。VPS 的 MediaMTX 有開 `overridePublisher`，兩邊同時推流會互相踢掉。
2. **Mac 的 OBS → 設定 → 串流**：
   - 服務選「自訂」，串流金鑰留空，不用登入 Twitch。
   - 伺服器填 `srt://srt.<DOMAIN>:8890?streamid=<跟 Moblin 一樣>&passphrase=<跟 Moblin 一樣>&latency=2000000`。
3. **輸出**：Apple VT HEVC（或 H.264）、CBR、關鍵影格 2 秒、AAC 160。
4. **碼率看飯店的上傳速度**：

   | 上傳速度 | 碼率 |
   |---|---|
   | 8 Mbps 以上 | 4000 kbps |
   | 5–8 Mbps | 2500 kbps |
   | 不到 5 Mbps | 改連手機熱點 |

   碼率不要低於 1200 kbps，那是 NOALBS 的 lowB 門檻。
5. **進階**：打開自動重新連線。macOS 也要允許 OBS 使用攝影機、麥克風和螢幕錄製。
6. **開始串流**：家裡 OBS 的 VPS-SRT 就會變成 Mac 的畫面，場景、浮層和 NOALBS 都照常運作。
7. **回到戶外時**：先讓 Mac 停止串流，再開 Moblin。順序反過來的話，兩邊會互相踢掉。

注意：
- 飯店 Wi-Fi 可能擋 UDP 或限速。正式開播前先試推幾分鐘，在家裡的 OBS 確認畫面正常。
- 不要直接推到 Twitch，因為家裡的 OBS 正在推同一個頻道。

## 量總延遲 / Measuring end-to-end latency
1. 用一個螢幕全螢幕開 `tools/delay.html`，它會顯示「秒.毫秒」。另一個螢幕開你自己的 Twitch 頻道。
2. 用手機鏡頭拍 delay.html 這一頁，直到數字塞滿畫面。
3. 兩個螢幕都入鏡時，截整個桌面。
4. delay.html 的秒數減掉 Twitch 畫面裡的秒數，就是觀眾看到的總延遲。連拍三次，取中間值。

參考值（網路好、開低延遲模式的觀眾）：
- 手機鏡頭經 VPS：SRT 延遲 2000 ms 時約 5.6 秒，照 3000 ms 時實測的 6.6 秒換算。
- Pocket 4：再多大約 1.2 秒（估計值，還沒實測）。
