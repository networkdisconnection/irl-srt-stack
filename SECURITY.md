# 安全 / Security

## 回報安全問題 / Reporting a vulnerability

請用 GitHub 的私下回報：這個 repo 的 **Security → Report a vulnerability**。不要開公開的 issue。
Please use GitHub private vulnerability reporting (Security → Report a vulnerability). Do not open a public issue.

## 這個 repo 裡沒有、也不能有的東西

- 帳號、密碼、passphrase、雜湊、各種 token（Cloudflare、Tunnel、Access、Uptime Kuma…）
- 私鑰、憑證、CA
- 真實的網域、公網 IP、Cloudflare 的帳號和 zone 編號
- GPS 記錄、隱私區、住家附近的座標、行程
- 個人資訊、log、資料庫

設定檔一律用 `${變數}` 或 `<代號>`，真實的值只放在各台主機的 `/opt/stacks/irl.env` 和權限 600 的檔案裡（清單見 [docs/configuration.md](docs/configuration.md)）。`.gitignore` 擋掉了常見的檔名（`.env`、`*.key`、`*.pem`、`*.crt`、`secrets/`、`state/`、`*.pmtiles`…），但它不是保證。

## 推上去之前

```
tools/check-public.sh                       # 檢查 git 會 commit 的所有檔案
git config core.hooksPath tools/hooks       # 每次 commit 自動檢查暫存的內容
```

它會檢查：
1. **gitleaks**（固定版本的官方映像，`dir` 模式，`--redact`）
2. **IPv4**：只允許私有網段、127/8、0.0.0.0、文件用的網段（192.0.2.0/24、198.51.100.0/24、203.0.113.0/24）和 `tools/check-public.allow` 裡審過的值
3. **座標**：小數 3 位以上的座標只允許 `tools/check-public.allow` 裡的公開地標
4. **你自己的禁用字清單**：預設 `~/.irl-public-denylist`，只放在你的機器上，**永遠不進 repo**。放網域、帳號、名字、Email、Wi-Fi 名稱、日期這類字串（格式見 `tools/check-public.py` 開頭）
5. **檔案大小和種類**：每個檔案 5 MiB 以下；二進位檔只能是圖片、字型或影片

輸出只有檔名、行號和規則名稱，不會印出命中的內容。

## 秘密不小心推上去了

只要上過 GitHub，就當作已經外洩，**就算當時是私有 repo 也一樣**：

1. 立刻停止，通知 repo 的擁有者。
2. 換掉那個秘密（做法見 [docs/operations.md](docs/operations.md) 的「換秘密」）。
3. 刪掉 repo 重建。不要靠改寫 git 歷史補救：複本、快取和 fork 都可能還留著。
