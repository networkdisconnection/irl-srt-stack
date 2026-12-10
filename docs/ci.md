# CI / CD

## CI：每次推送自動檢查

`.github/workflows/ci.yml` 在每次推送到 main、每個 pull request（也可以在 Actions 頁面手動）執行 `tools/ci/run.sh`。

| 檢查 | 內容 |
|---|---|
| public check | `tools/check-public.py`：gitleaks、公網 IPv4、座標、檔案大小與類型。私人黑名單只在維護者的機器上，CI 上顯示 SKIPPED |
| python syntax | 所有 Python 檔（含沒有副檔名、以 python 執行的腳本） |
| unit tests | `tests/test_*.py`，例如 srt-failover 的離線情境：VPS 真的掛掉要切、Pi 自己斷網不能切 |
| render templates | 用 `tools/ci/ci.env` 的假值，把 `pi/*`、`vps/*` 每個資料夾經 `tools/render.py` 產生一次；有沒定義的變數就失敗 |
| javascript syntax | 浮層的 JS 模組和頁面內的 `<script>`，`node --check` |
| docker compose config | 每個產生出來的 `compose.yaml` |
| nginx -t | overlay 的 nginx 設定，用 compose 裡釘住的同一個映像 |
| caddy validate | VPS 的 Caddyfile，用 compose 裡釘住的同一個映像 |
| nft -c | VPS 的兩份防火牆規則 |
| shellcheck | 所有 shell 腳本，警告等級以上 |
| powershell parse | 所有 `.ps1` 的語法 |

- 不碰任何正在跑的服務。所有東西都產生在暫存資料夾，憑證也是臨時產生的假憑證。
- 沒有 secrets，也沒有第三方 action。唯一的權限是這次工作自己的唯讀 token，只用來抓這個 repo。
- 輔助映像（node、shellcheck、alpine）都以 digest 釘住；服務映像直接讀各 `compose.yaml` 裡釘的版本。

在自己的機器上跑一樣的檢查（需要 bash、python3、openssl、docker）：
```
tools/ci/run.sh
```
沒裝 `pwsh` 時，本機會略過 PowerShell 那一項（SKIP）；GitHub 上一定會跑。

## CD：還沒做（規劃）

CD 預定採用「Pi 主動拉、手動確認」：
- 在 Pi 上執行部署指令，它先確認要部署的 commit 在 GitHub 上 CI 是綠的，再用 `tools/render.py` 和該台機器上的私密 `irl.env` 產生設定，做 smoke test，失敗就自動換回原本的檔案。
- GitHub 不存任何 Pi 或 VPS 的金鑰、不開任何連進家裡的路：GitHub 帳號被盜也不等於主機被拿走。
- 前提是線上的檔案全部改成由這個 repo 產生（目前有些是在機器上直接改的），所以排在出國之後。
