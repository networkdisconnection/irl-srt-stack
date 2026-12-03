# 設計決策

## 用 SRT，不用 RTMP
- SRT 跑在 UDP 上，有重傳和延遲緩衝：手機網路掉幾個封包或抖動一下，畫面不會跟著卡。RTMP 走 TCP，一掉封包整條連線就塞住。
- SRT 的 passphrase 會加密影像；`streamid` 可以帶帳號和密碼，推流和讀取用不同的權限。
- 所以兩台 MediaMTX 都只開 SRT，RTMP 全部關掉。

## Moblin 用 Official（libsrt）實作
Moblin 有不只一種 SRT 實作。只有 **Official**（libsrt）會把網址裡的 `passphrase` 套用到連線上；用其他實作時，伺服器要求 passphrase 的話會連不上。

## OBS 用 IP 連 VPS，不用網域
自動切換只改 `srt.<DOMAIN>` 這一筆 DNS，讓**手機**改推到家裡。OBS 如果也用 `srt.<DOMAIN>`，切到家裡時它也會跟著連到家裡的外部 IP，繞一圈回到自己家，而且跟手機一樣要等 DNS 過期。用 VPS 的 IP 直接連，OBS 這一段永遠固定；家裡那一路由 OBS 的第二層來源（區網直接讀 Pi）接手。

## Pi 主動連 VPS
- Pi 讀 VPS 的狀態和 GPS，都是 Pi 主動連 `hub.<DOMAIN>`（HTTPS + mTLS）。家裡不用開對外的埠（備援用的 UDP 8890 除外），VPS 也不用知道家裡的 IP。
- VPS 被攻破時，攻擊者也沒有一條現成的路可以進到家裡。
- 家裡換 IP、斷線重連都不影響：下一次請求就連上了。

## SRTLA：評估過，這一版沒有做
SRTLA 把兩條以上的網路（例如兩張 SIM 卡）綁在一起送同一路 SRT，可以撐過單一條網路的長時間斷線（見 [latency.md](latency.md)）。這一版沒有做：要多一台接收端、多一組手機或硬體設定，整套切換的邏輯也要重新設計。需要時可以在 VPS 上加一個 SRTLA 接收端，接到同一台 MediaMTX。

## 要不要推到 Docker Hub？不要

1. 大部分服務用官方映像（MediaMTX、Caddy、cloudflared、Uptime Kuma、nginx），用 digest 釘住。
2. 自己的部分（gps、overlay、srt-failover）都很小。在每台機器上用 `docker compose build` 建；arm64 的 Pi 和 amd64 的 VPS 各自建自己的。
3. Docker Hub 會多出帳號、token、多架構建置、版本和基底映像更新要管。帳號被盜的話，就變成一條攻擊使用者的路。
4. 絕對不要推在 Pi 上建好的映像：裡面可能有建置時的設定。
5. 以後想做一行安裝：用 GitHub Actions 在打 tag 時建多架構映像、推到 GHCR，映像裡不放任何設定。
