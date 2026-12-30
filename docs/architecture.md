# 架構

`<DOMAIN>` 是你的網域（文件裡寫成 `example.com`），`<PI_IP>`、`<VPS_PUBLIC_IP>` 等是各自的 IP。設定值的完整清單見 [configuration.md](configuration.md)。

## 影像怎麼走

```
平常：
  Moblin ──SRT──▶ srt.<DOMAIN>（DNS only，指向 VPS）──▶ VPS 的 MediaMTX :8890（路徑 irl）
  OBS（家裡）──SRT 讀取，直接用 <VPS_PUBLIC_IP>──▶ VPS 的 MediaMTX ──▶ OBS 合成 ──▶ Twitch

VPS 掛掉時：
  Moblin ──SRT──▶ srt.<DOMAIN>（改指到家裡固定 IP）──▶ 路由器 UDP 8890 轉發 ──▶ Pi 的 MediaMTX
  OBS ──SRT 讀取（區網）──▶ Pi 的 MediaMTX
```

- **推流**要帳號、密碼和推流 passphrase（`streamid=publish:irl:<帳號>:<密碼>`，passphrase 讓 SRT 加密）。Pi 上的 MediaMTX 用跟 VPS 同一組推流帳密和 passphrase，所以切到家裡時手機不用改任何設定。
- **OBS 有兩層 SRT 來源**疊在同一個位置：上層讀 VPS（帶讀取帳密和讀取 passphrase，latency 0.5 秒），下層讀 Pi（只限區網，不用帳密）。上層沒畫面時，下層自動露出來。細節見 [pc/README.md](../pc/README.md)。
- **OBS 用 IP 連 VPS**，不用 `srt.<DOMAIN>`：切換時只有手機那一段改指到家裡，OBS 這段不會跟著跑掉（見 [decisions.md](decisions.md)）。

### 推流狀態怎麼讀

NOALBS、OBS 浮層和 GPS 程式都要知道「現在有沒有在推、碼率多少」。MediaMTX 的 API 在 VPS 和 Pi 上都只綁 `127.0.0.1`，外面讀不到，所以：

| 讀的人 | 網址 | 經過 |
|---|---|---|
| NOALBS 的 `vps-srt`（優先） | `http://<PI_IP>:8096/v3/paths/get/irl` | Pi 的 nginx（:8096）→ mTLS（憑證 CN=pi-hub-client）→ `hub.<DOMAIN>` 的 Caddy → VPS MediaMTX API |
| NOALBS 的 `mediamtx-srt` | `http://<PI_IP>:8097/v3/paths/get/irl` | Pi 的 nginx（:8097）唯讀閘道 → Pi 的 MediaMTX API |
| OBS 浮層 | `http://<PI_IP>:8097/…`、`/vps/…` | 同上兩條，同源，不用 CORS |
| srt-failover | `http://<PI_IP>:8096/health` | VPS 的 MediaMTX API 有回應才回 200 |

兩個閘道都只放行少數幾個 GET 網址，其他一律 404；來源只限區網和 Pi 本機。

`:8096` 和 `:8097` 只收用 IP 或 `localhost` 開的請求，用別的名稱開一律回 403。惡意網頁可以把自己的網域改指到這台 Pi（DNS rebinding），瀏覽器會以為是同一個來源，把推流狀態和手機的 IP 交給它；那時請求帶的還是它自己的網域。GPS 接收端也有同樣的檢查。

## GPS 怎麼走

```
OwnTracks（iPhone）──HTTPS POST /pub，Basic auth──▶ gps.<DOMAIN>（VPS 的 Caddy）──▶ gps-relay（127.0.0.1:9180）
                                                                                    只在記憶體、最多 60 分鐘
Pi 的 gps ──每 5 秒，mTLS（CN=pi-gps）──▶ hub.<DOMAIN>/export ──▶ 新的點
   ├─▶ /gps  遙測浮層：速度、距離、天氣、地名（不含座標）
   ├─▶ /map  地圖浮層：座標、航向、本次推流的軌跡（在隱私區裡整包隱藏）
   └─▶ /pos  外部程式（需要 Bearer token）
```

- VPS 掛掉時，OwnTracks 可以改送到 Pi 的 `http://<PI_IP>:8098/pub`（手機經 WireGuard 回家），兩個來源依時間戳合併。
- 外部程式可以用 gps 服務的 `/pos` 讀目前位置（只給私有網段，要帶 `POS_TOKEN`），再用自己的 `/api/trip/gps` 之類的端點轉出去。
- 端點和設定的細節見 [pi/gps/README.md](../pi/gps/README.md)。

## Pi 一律主動往外連

- 平常的路徑上，家裡不用開任何對外的埠：Pi 讀 VPS 的狀態和 GPS 都是 Pi 主動連 `hub.<DOMAIN>`（HTTPS + mTLS）。
- 唯一要開的是**備援那條路**：家裡固定 IP 那條線（WAN2）把 UDP 8890 轉發到 Pi 的 MediaMTX。它也有推流帳密和 passphrase 保護。
- VPS 不需要知道家裡的 IP，也不能主動連進家裡。

## 自動切換

`pi/srt-failover` 每 10 秒檢查兩件事：VPS（經 `:8096/health`）和 Pi 自己的 MediaMTX。VPS 沒有回應時，再分清楚是 VPS 壞了，還是只有家裡到 VPS 的線路不通：VPS 的 SRT 埠有回應，或從 Cloudflare 連得到它、從家裡卻連不到，都算後面這種。

| 情況 | 動作 |
|---|---|
| 指向 VPS，VPS 連續 3 次失敗、而且 Pi 正常 | 經 Cloudflare API 把 `srt.<DOMAIN>` 改指到 `HOME_WAN2_IP`（TTL 60）。實測約 24 秒完成 |
| 同上，但只是家裡到 VPS 的線路不通 | 先不切，連續失敗 18 次（3 分鐘）才切。這種狀況多半一分鐘就好，手機到 VPS 也沒有斷，每次都切的話是白切 |
| 指向家裡，VPS 連續正常 10 分鐘 | 改回 VPS。手機要等下一次重新連線（重新開播）才會回到 VPS |
| 指向家裡，但 Pi 的 MediaMTX 壞了、VPS 已經連續 3 次正常 | 不等 10 分鐘，直接改回 |
| Pi 的 MediaMTX 不正常 | 絕對不切到家裡（強制模式也一樣） |
| Pi 連不到 Cloudflare API（連線錯誤：多半是 Pi 或家裡自己斷網） | 這段期間 VPS 的檢查失敗不算數；網路恢復、讀到 DNS 記錄後，VPS 要再連續失敗 3 次才切。避免 Pi 斷網再接回的那一刻誤切到家裡 |

- 兩次自動切換至少隔 5 分鐘；每次改完都用 API 讀回確認。
- 啟動時先讀 DNS 現在指向哪裡，從那個狀態接著運作；每 60 秒重讀一次，被手動改掉也跟得上。
- 「從 Cloudflare 連不連得到 VPS」要有一個放在 VPS 上、經過 Cloudflare Tunnel、不用登入、正常時回 200 的網址，填在 `.env` 的 `VPS_ELSEWHERE_URL`。沒有就留空，只看 SRT 埠。
- 管理指令：`/opt/stacks/srt-failover/srtctl status | force-home | force-vps | auto`。

### 場景怎麼切（NOALBS）

NOALBS 讀兩個伺服器的狀態（`vps-srt` 優先 0、`mediamtx-srt` 優先 1），用正在收流的那一個決定場景：

| 門檻 | 值 | 結果 |
|---|---|---|
| 碼率低於 `low` | 1200 kbps | lowB（畫面加上「訊號不穩」） |
| 碼率低於 `offline`，或沒有推流 | 500 kbps | BRB |
| RTT 高於 `rtt` / `rttOffline` | 4500 / 5000 ms | lowB / BRB |
| 在 BRB 連續 `offlineTimeout` | 30 分鐘 | 自動停播 |

- `onlySwitchWhenStreaming` 是 true：沒開播時不切場景。
- 兩組 `statsUrl` 都經過 Pi。Pi 掛掉時 NOALBS 讀不到狀態會切到 BRB，處理方式見 [operations.md](operations.md)。

## 隱私

- **VPS 上的 GPS 只在記憶體**，最多留 60 分鐘，不寫磁碟，log 裡沒有座標。OwnTracks 送來的其他資料（Wi-Fi 名稱、地址等）一律丟掉，只留 Pi 用得到的欄位。
- **Pi 上**：`gps/data/state.json` 只存最後一個位置、今日距離這類數字（資料夾 700）；兩條軌跡只在記憶體，重啟就清空。
- `/gps` 不含座標；`/map` 在**隱私區**（`PRIVACY_ZONES`）裡只回 `hidden`，軌跡在圈內的部分也不給。圓心不要剛好放在家門口、半徑 500 公尺以上。
- 對外查詢只送粗略的座標：天氣（Open-Meteo）四捨五入到 0.1 度（約 11 公里），地名（Nominatim）到 0.01 度（約 1 公里）。
- 地圖圖資放在 Pi 上，地圖浮層不連任何第三方。

## 安全設計

| 層 | 做法 |
|---|---|
| mTLS | Pi 上的私有 CA（P-256，10 年）簽兩張用戶端憑證（P-256，730 天，只能用來做用戶端驗證）：CN=pi-hub-client 給 nginx，CN=pi-gps 給 gps。VPS 的 Caddy 只接受這個 CA 簽的憑證，再依 CN 決定能讀哪些路徑。到期前 10 天由 `irl-cert-renew` 自動換新。 |
| MediaMTX | 推流和讀取各自要帳密和不同的 passphrase；帳密只存 SHA-256 雜湊。API 只綁本機，經 Caddy 時只放行兩個 GET 路徑，並帶 Basic auth。 |
| VPS 防火牆 | 入站預設丟棄，只放行 443/tcp（Caddy）、8890/udp（SRT）和 22/tcp。22/tcp 另外只放行允許的國家、Docker bridge（Cloudflare Tunnel）和手動加的單一 IP。SSH 只用金鑰。 |
| Cloudflare Access | 管理用的 SSH 走 Tunnel，不必對全世界開 22；自動化（Pi 上的 `ssh vps`）用 Access service token。 |
| Pi | 對外只有備援用的 UDP 8890。浮層和閘道只給區網；gps 的端點只給私有網段，CORS 只回給浮層的來源。 |
| OBS WebSocket | 4455 埠，開啟認證。Windows 防火牆只放行本機、WireGuard 網段和一台指定的裝置（`pc/windows/fw-obs-websocket-4455.ps1`）。 |
| 容器 | 非 root、唯讀檔案系統、拿掉所有 capability、不能提權；映像都用多架構 digest 釘住。 |
| 秘密 | 只放在各台機器的 `.env` 和權限 600 的檔案裡。交接腳本只印一次，印完就刪掉。 |

## 程式註解裡的「方案 B 第 N 階段」

那是開發時的分期，對照如下：第 1 階段影像經 VPS、第 2 階段 GPS 經 VPS、第 3 階段收尾強化（關掉 RTMP、CORS、監控、釘映像）、第 4 階段自動切換。「E5」是第 4 階段用真的手機測自動切換的那一項（記錄工具 `pi/srt-failover/tools/e5-phone-test.py`）。
