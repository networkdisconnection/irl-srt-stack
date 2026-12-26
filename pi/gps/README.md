# gps：GPS 接收端（v5.2）

OwnTracks 的定位進來、OBS 浮層要的資料出去。`app.py` 只用 Python 標準函式庫。
精確座標只留在這台 Pi 上；對外只查天氣，而且查之前先把座標四捨五入到 0.1 度（約 11 公里）。

```
iPhone（OwnTracks）──HTTPS──▶ VPS 的 gps-relay（只在記憶體，最多 60 分鐘）
                                   ▲
              每 5 秒經 hub（mTLS，用戶端憑證 CN=pi-gps）拉新的點
                                   │
                         這個程式（:8098）──▶ OBS 浮層（/gps、/map）
                                           └─▶ 外部程式（/pos）
```

## 端點

| 端點 | 用途 | 存取 |
|---|---|---|
| `POST /pub` | 直接收 OwnTracks 的定位（VPS 掛掉時的備援，手機經 WireGuard 送到這裡） | Basic 驗證（`PUB_USER`、`PUB_PASS`） |
| `GET /gps` | 遙測浮層：速度、距離、天氣、地名，**不含座標** | 只給私有網段（可選 `READ_TOKEN`，`?t=`） |
| `GET /map` | GPS 地圖浮層：座標（5 位小數）、航向、本次推流的軌跡；在隱私區裡只回 `hidden` | 只給私有網段（可選 `READ_TOKEN`，`?t=`） |
| `GET /pos` | 外部程式（例如同一台機器上的其他網站）：目前座標、精度、時間、今天的軌跡 | 只給私有網段，而且要 `Authorization: Bearer <POS_TOKEN>`；`POS_TOKEN` 空著就關閉 |
| `GET /health` | 健康檢查 | 都可以 |

- `/gps`、`/map` 的 CORS 只回給 `CORS_ORIGINS`（預設 `http://<PI_IP>:8097`，OBS 浮層的來源）。區網裡的瀏覽器開到別的網頁，在背景讀這兩個端點會被擋下。
- `/gps`、`/map` 只收用 IP、`localhost`、或 `CORS_ORIGINS` 裡的名稱連進來的請求，其他一律回 403。惡意網頁可以把自己的網域改指到這台 Pi（DNS rebinding），瀏覽器會以為是同一個來源、把座標交給它；那時請求帶的還是它自己的網域。想用自己的名稱開浮層，把 `CORS_ORIGINS` 改成那個名稱就可以。
- 認證失敗只記一行（只記 IP，不記路徑和內容）。

## 設定

都在 `compose.yaml` 的 `environment:`，值來自同一個資料夾的 `.env`（範例見 `pi/.env.example`）。

| 變數 | 預設 | 說明 |
|---|---|---|
| `PUB_USER`、`PUB_PASS` | 空 | `POST /pub` 的帳密（備援用；VPS 那邊的帳密由 `setup-vps.sh` 另外產生） |
| `READ_TOKEN` | 空 | 設了以後 `/gps`、`/map` 要帶 `?t=` |
| `POS_TOKEN` | 空 | `/pos` 的 Bearer token；空 = 關閉 `/pos` |
| `PRIVACY_ZONES` | 空 | 隱私區，格式見下面 |
| `TZ_OFFSET_HOURS` | `8` | 「今日距離」和今天的軌跡在 UTC+N 的午夜歸零。出國時改成當地時區 |
| `CORS_ORIGINS` | `http://<PI_IP>:8097` | 逗號分隔 |
| `UPSTREAM_URL` | 空 | VPS 暫存服務的網址（`https://hub.<DOMAIN>/export`）；空 = 只收本機 `/pub` |
| `MTX_URL` | `http://<PI_IP>:8097` | overlay 唯讀閘道的根網址，用來看 Pi 的 MediaMTX 有沒有在推流 |
| `MTX_VPS_URL` | 空 | Pi overlay 的 `:8096`，用來看 VPS 的 MediaMTX 有沒有在推流 |
| `SESSION_GAP` | `1800` | 離線超過幾秒再開播，才算新的一場 |

## 行為

- **本次距離**（`/gps`、`/map` 的 `session_km`）和本次軌跡：每 5 秒看一次 Pi 和 VPS 的 MediaMTX，任一邊在推就算「在推」。離線超過 `SESSION_GAP` 秒再開播才算新的一場；換網路、切 App 這類短暫中斷都算同一場。
- **里程用錨點法**：離上一個錨點超過 max(5 m, 2 × 這筆的精度) 才累加，站著不動時的 GPS 飄移不會被算成距離。比最新一筆還舊、或不是今天的定位（OwnTracks 補送的佇列）一律略過。
- **兩條軌跡都只在記憶體**（重啟就清空）：精度 ≤ 30 m、離上一點 ≥ 10 m 才記，最多 2,000 點。
  - 今天的軌跡（`/pos`）：`TZ_OFFSET_HOURS` 的午夜清空。
  - 本次推流的軌跡（`/map`）：新的一場開播時清空。
- **VPS 和本機 `/pub` 的點**依 OwnTracks 的 `tst` 排序合併，同一個 `tst` 只算一次。

## 隱私區

`PRIVACY_ZONES="緯度,經度,半徑公尺;緯度,經度,半徑公尺"`，半徑 50～50000，看不懂的段落會略過並在啟動時印出來。

```
PRIVACY_ZONES="25.0478,121.5170,600;25.0340,121.5645,400"   # 範例：台北車站、台北 101
```

- 人在圈內時 `/map` 只回 `hidden`，軌跡在圈內的部分不給。
- 圓心不要剛好放在家門口（偏一兩百公尺）、半徑 500 公尺以上，否則從軌跡進出圓圈的位置就能反推出圓心。
- 改完要重建容器：`docker compose up -d --force-recreate`。啟動訊息的 `privacy_zones=N` 是讀到幾個。

## 憑證和帳密

- `mtls/pi-gps.crt`、`mtls/pi-gps.key`：連 hub 用的用戶端憑證（CN=pi-gps）。產生方式見 `docs/setup.md`，到期前由 `pi/cert-renew` 自動換新。私鑰是 `root:irlcert` 640，容器靠 `group_add` 讀。
- `setup-vps.sh`：產生 OwnTracks 送到 VPS 用的帳密（Pi 上只留明文給交接用，VPS 只拿到 bcrypt 雜湊）。
- `handoff-once.sh`：把要設定到手機 OwnTracks 的網址和帳密印一次，印完就刪掉。

## 更新

```
docker compose up -d --build
```

重啟期間 OwnTracks 送不進來的點，會由 VPS 暫存、或由手機稍後重送。
