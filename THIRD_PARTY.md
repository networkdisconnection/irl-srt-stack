# 第三方元件 / Third-party components

程式是 MIT（[LICENSE](LICENSE)）。下面這些是別人的作品，各有自己的授權。
The code is MIT ([LICENSE](LICENSE)). These parts are other people's work under their own licenses.

## 放在這個 repo 裡的檔案 / Files in this repository

除了 `style.json`，這些檔案都跟上游發佈的內容一模一樣，沒有改過。`style.json` 是這個專案自己的地圖樣式：用 Protomaps basemaps 的圖層定義產生，再換了顏色、字型和路名的語言。五個檔案的 SHA-256 記在 `tools/check-public.allow`：雜湊相符時，座標檢查才跳過它們（其他檢查照做）；檔案改了，座標檢查會失敗，人工看過再更新雜湊。各自的授權全文放在同一個資料夾。

| 元件 / Component | 版本 / Version | 授權 / License | 檔案 / Files（`pi/overlay/html/map/`） | 授權全文 / Text | 來源 / Source |
|---|---|---|---|---|---|
| MapLibre GL JS | 6.19.0 | BSD-3-Clause（含 mapbox-gl-js v1.13 以前的程式碼 BSD-3-Clause、glfx.js MIT、d3-color 的部分 BSD-3-Clause） | `maplibre-gl.mjs`、`maplibre-gl-worker.mjs`、`maplibre-gl.css` | `LICENSE.maplibre-gl.txt` | npm `maplibre-gl@6.19.0` |
| PMTiles（JavaScript） | 4.5.0 | BSD-3-Clause | `pmtiles.js` | `LICENSE.pmtiles.txt` | npm `pmtiles@4.5.0` 的 `dist/pmtiles.js`；授權全文取自 GitHub 的 protomaps/PMTiles（npm 套件沒有附） |
| Protomaps basemaps | 5.7.2 | 程式碼 BSD-3-Clause；視覺設計 CC0；部分圖示 MIT（Mapzen）；圖層結構改編自 Tilezen | `style.json`（用它的圖層定義產生，顏色、字型、路名語言是自己改的） | `LICENSE.protomaps-basemaps.md` | npm `@protomaps/basemaps@5.7.2`；授權全文取自 GitHub 的 protomaps/basemaps |

`LICENSES.txt` 是浮層隨附的合併版授權說明，內容同上。

## 架設時才下載的 / Downloaded when it is set up

| 元件 / Component | 授權 / License | 用在 / Used for |
|---|---|---|
| OpenStreetMap 資料（經 Protomaps 的 PMTiles） | ODbL，© OpenStreetMap contributors | 地圖圖資，自己做（[docs/tiles.md](docs/tiles.md)） |
| MediaMTX（`bluenviron/mediamtx`） | MIT | VPS 和 Pi 的收流 |
| Caddy（`caddy`） | Apache-2.0 | VPS 的 hub 和 gps |
| cloudflared（`cloudflare/cloudflared`） | Apache-2.0 | VPS 的 Tunnel、Pi 的 Access SSH |
| nginx（`nginx/nginx-unprivileged`） | BSD-2-Clause | Pi 的浮層和閘道 |
| Uptime Kuma（`louislam/uptime-kuma`） | MIT | Pi 的監控 |
| Python（`python:3.12-alpine`） | PSF License | gps、gps-relay、srt-failover |
| gitleaks（`ghcr.io/gitleaks/gitleaks`） | MIT | `tools/check-public.sh` |

映像都用多架構 digest 釘住（見各個 `compose.yaml`）。

## 執行時會連的服務 / Services used while it runs

| 服務 / Service | 用在 / Used for | 送出的資料 / Data sent |
|---|---|---|
| Open-Meteo | 遙測浮層的天氣 | 四捨五入到 0.1 度的座標 |
| Nominatim（OpenStreetMap） | 遙測浮層的地名 | 四捨五入到 0.01 度的座標 |
| Cloudflare API | 自動切換改 DNS、token 到期檢查 | DNS 記錄 |

使用條款以各服務的官網為準。

## 搭配使用、但不包含在這裡的 / Used with it, not included

OBS Studio、NOALBS、Moblin、OwnTracks：授權見各自的專案。
