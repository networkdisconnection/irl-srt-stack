# 安全 / Security

## 回報安全問題 / Reporting a vulnerability

請用 GitHub 的私下回報：這個 repo 的 **Security → Report a vulnerability**。不要開公開的 issue，也不要在別人正在用的主機上測試；`tools/ci/run.sh stack` 可以在自己的電腦上啟動一整套。

Please use GitHub's private vulnerability reporting (**Security → Report a vulnerability**). Do not open a public issue, and do not test on somebody else's machines: `tools/ci/run.sh stack` starts the whole stack on your own.

## 支援的版本 / Supported versions

只有 `main` 最新的內容會修正。
Only the latest state of `main` gets fixes.

## 這裡沒有、也不能有的東西 / What must never be in here

- 帳號、密碼、passphrase、雜湊、各種 token（Cloudflare、Tunnel、Access、Uptime Kuma…）/ accounts, passwords, passphrases, hashes, tokens of any kind
- 私鑰、憑證、CA / private keys, certificates, CAs
- 真實的網域、公網 IP、Cloudflare 的帳號和 zone 編號 / real domains, public IP addresses, Cloudflare account and zone IDs
- GPS 記錄、隱私區、住家附近的座標、行程 / GPS tracks, privacy zones, positions near a home, travel plans
- 個人資訊、log、資料庫 / personal data, logs, databases

設定檔一律用 `${變數}` 或 `<代號>`，真實的值只放在各台主機的 `/opt/stacks/irl.env` 和權限 600 的檔案裡（清單見 [docs/configuration.md](docs/configuration.md)）。`.gitignore` 擋掉了常見的檔名（`.env`、`*.key`、`*.pem`、`*.crt`、`secrets/`、`state/`、`*.pmtiles`…），但它不是保證。

Settings use `${VARIABLES}` or `<PLACEHOLDERS>`; the real values live only on each machine, in `/opt/stacks/irl.env` and in files with mode 600.

## 推上去之前 / Before you push

```sh
tools/check-public.sh                       # 檢查 git 會 commit 的所有檔案 / every file git would commit
git config core.hooksPath tools/hooks       # 每次 commit 自動檢查暫存的內容 / the same before each commit
```

它會檢查：

1. **gitleaks**（固定版本的官方映像，`dir` 模式，`--redact`）
2. **IPv4**：只允許私有網段、127/8、0.0.0.0、文件用的網段（192.0.2.0/24、198.51.100.0/24、203.0.113.0/24）和 `tools/check-public.allow` 裡審過的值
3. **座標**：小數 3 位以上的座標只允許 `tools/check-public.allow` 裡的公開地標
4. **你自己的禁用字清單**：預設 `~/.irl-public-denylist`，只放在你的機器上，**永遠不進 repo**。放網域、帳號、名字、Email、Wi-Fi 名稱、日期這類字串（格式見 `tools/check-public.py` 開頭）
5. **檔案大小和種類**：每個檔案 5 MiB 以下；二進位檔只能是圖片、字型或影片

輸出只有檔名、行號和規則名稱，不會印出命中的內容。
It looks for secrets, public IPv4 addresses, coordinates, your own list of forbidden words and unexpected files, and prints only the file, the line and the rule.

## 秘密不小心推上去了 / If a secret was pushed

只要上過 GitHub，就當作已經外洩，**就算當時是私有 repo 也一樣**：

1. 馬上停下來，不要再推。
2. 換掉那個秘密（做法見 [docs/operations.md](docs/operations.md#換秘密)）。
3. 刪掉 repo 重建。不要靠改寫 git 歷史補救：複本、快取和 fork 都可能還留著。

A secret that has reached GitHub is a leaked secret, even in a private repo: stop, change the secret, then delete and recreate the repo. Rewriting the history is not enough.
