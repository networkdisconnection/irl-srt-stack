# CI / CD

## CI：每次推送自動檢查

`.github/workflows/ci.yml` 在每次推送到 main、每個 pull request（也可以在 Actions 頁面手動）執行 `tools/ci/run.sh`，分成兩半同時跑。

### `checks`：檔案、範本、設定、單元測試

| 檢查 | 內容 |
|---|---|
| public check | `tools/check-public.py`：gitleaks、公網 IPv4、座標、檔案大小與類型。私人黑名單只在維護者的機器上，CI 上顯示 SKIPPED |
| unit tests | `tests/test_*.py`，在正式用的同一個 Python 映像裡跑：切換程式（VPS 真的掛掉要切、Pi 自己斷網不能切）、GPS 接收端（距離、隱私區、誰可以讀什麼）、GPS 暫存服務（收什麼、拒絕什麼、記錄裡沒有座標）、OBS 場景範本（浮層的大小跟 `pc/README.md` 寫的一樣） |
| python syntax and imports | 所有 Python 檔（含沒有副檔名、以 python 執行的腳本），也不能有沒用到的 import |
| javascript syntax | 浮層的 JS 模組和頁面內的 `<script>`，`node --check` |
| compose files | 每個產生出來的 `compose.yaml` 都要能載入；映像一律以 digest 釘住，同一個映像在整個 repo 只能有一個版本；容器要唯讀、`cap_drop: ALL`、`no-new-privileges`（Uptime Kuma 例外，它要讀 docker.sock） |
| nginx -t、caddy validate | 用 compose 裡釘住的同一個映像檢查 |
| nft -c、systemd units | VPS 的兩份防火牆規則；兩台機器的 systemd 單元 |
| VPS firewall, loaded | 在一個用完就丟的容器裡真的載入 `host-firewall.nft`，從外面試：IPv4、IPv6 都 ping 得到，443 連得上，沒開放的埠連不上 |
| shellcheck、powershell parse | 所有 shell 腳本（警告等級以上）、所有 `.ps1` 的語法 |

開始之前會先用 `tools/ci/ci.env` 的假值，把 `pi/*`、`vps/*` 每個資料夾經 `tools/render.py` 產生一次；有沒定義的變數就失敗。

### `stack`：整套真的跑起來

`tests/stack/stack.py` 在一個獨立的 Docker 網路裡放一台「VPS」和一台「Pi」，用每個資料夾自己的 `compose.yaml` 和釘住的映像把服務全部開起來，然後照平常的用法走一遍：

- **SRT**：帳密、passphrase、路徑對了才能推，OBS 用讀取帳號看得到影像和聲音，拿手機的帳號來看就不行。
- **hub 和 gps**：沒有憑證、別家 CA 的憑證連不上；每張憑證只讀得到自己該讀的路徑；OwnTracks 的密碼、大小上限、HSTS。
- **GPS**：手機送出的定位經 VPS 到 Pi，距離、電量正確；用別的網域開 `/map` 會被擋；進了隱私區就不給座標。
- **浮層**：用 Chrome 真的打開四個頁面，看得到速度、延遲、地圖，主控台沒有錯誤；區網以外的位址什麼都讀不到。
- **自動切換**：停掉 VPS 的 MediaMTX，DNS 改到家裡、手機用同一組設定推到 Pi、OBS 從 Pi 讀得到；VPS 回來以後再切回去。
- 容器真的是唯讀、非 root；要求停止時自己會結束；所有記錄裡沒有密碼、token、座標。

換掉的只有：Let's Encrypt（改用當場做的憑證）、Cloudflare 的 API（`tests/stack/fake_cloudflare.py`）、切換的等待時間。cloudflared 和 Uptime Kuma 要有帳號才能跑，不在裡面。

### 共同的原則

- 不碰任何正在跑的服務。所有東西都產生在暫存資料夾和獨立的 Docker 網路，不佔用主機的埠，憑證和密碼都是臨時產生的。
- 沒有 secrets，也沒有第三方 action。唯一的權限是這次工作自己的唯讀 token，只用來抓這個 repo。
- 輔助映像（node、shellcheck、alpine）都以 digest 釘住；服務映像直接讀各 `compose.yaml` 裡釘的版本。
- 哪一項沒過、最後幾行說什麼，都會標在那一次執行的頁面上，不用翻整份記錄。

在自己的機器上跑一樣的檢查（需要 bash、python3、openssl、docker；`stack` 還要支援 SRT 的 ffmpeg，看浮層要 Chrome）：
```
tools/ci/run.sh            # 全部
tools/ci/run.sh checks     # 只跑前一半
tools/ci/run.sh stack      # 只跑後一半
```
機器上沒有的工具（`pwsh`、ffmpeg、Chrome）那幾項會略過；GitHub 上一定會跑。Chrome 不在平常的位置時，用 `CHROME_BIN=/路徑/chrome` 指定；`CHROME_BIN=` 是不測頁面。

## CD：還沒做（規劃）

CD 預定採用「Pi 主動拉、手動確認」：
- 在 Pi 上執行部署指令，它先確認要部署的 commit 在 GitHub 上 CI 是綠的，再用 `tools/render.py` 和該台機器上的私密 `irl.env` 產生設定，做 smoke test，失敗就自動換回原本的檔案。
- GitHub 不存任何 Pi 或 VPS 的金鑰、不開任何連進家裡的路：GitHub 帳號被盜也不等於主機被拿走。
- 前提是線上的檔案全部改成由這個 repo 產生（目前有些是在機器上直接改的），所以排在出國之後。
