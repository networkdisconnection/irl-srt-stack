# irl-srt-stack

[![CI](https://github.com/networkdisconnection/irl-srt-stack/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/networkdisconnection/irl-srt-stack/actions/workflows/ci.yml)

**用 SRT 從手機做戶外（IRL）直播的整套架構：手機 → VPS → 家裡的 OBS → Twitch，加上自動切換、GPS 浮層和地圖。**

*A complete IRL streaming stack over SRT: phone → VPS → OBS at home → Twitch, with automatic failover, GPS overlays and a live map.*

## 可以做什麼 / Features

- **手機送畫面，家裡的 OBS 播出去。** iPhone 用 Moblin 把 SRT 推到 VPS，OBS 從 VPS 讀進來，加上浮層再送到 Twitch。
- **訊號變差會自己換場景。** NOALBS 看碼率，在「IRL」「低碼率」「BRB」之間切換。
- **VPS 掛掉時自動改走家裡。** 大約 24 秒切過去，VPS 恢復之後自動改回來，手機不用重新設定。
- **GPS 浮層**：速度、距離、天氣、地名、即時地圖。住家附近可以設成隱私區，定位在 VPS 上只放在記憶體，最多 60 分鐘。
- **監控和通知**：服務出問題會寄 Email，用戶端憑證到期前會自動換新。

這一套是給一個人用的，OBS 放在家裡。想架一個讓幾位使用者一起用的，看另一個專案 [irl-relay-station](https://github.com/networkdisconnection/irl-relay-station)。

## 架構 / Architecture

```mermaid
flowchart LR
  phone["iPhone<br/>Moblin（SRT）<br/>OwnTracks（GPS）"]
  subgraph VPS
    mtx["MediaMTX<br/>SRT :8890"]
    caddy["Caddy :443<br/>hub（mTLS）· gps"]
    relay["gps-relay<br/>只在記憶體 · 60 分鐘"]
  end
  subgraph HOME["家裡 / Home"]
    pi["Raspberry Pi<br/>overlay · gps · srt-failover<br/>MediaMTX（備援）"]
    pc["Windows PC<br/>OBS + NOALBS"]
  end
  twitch["Twitch"]
  phone -- "SRT · srt.&lt;DOMAIN&gt;" --> mtx
  phone -- "HTTPS · gps.&lt;DOMAIN&gt;" --> caddy
  caddy --> relay
  pc -- "SRT 讀取（用 VPS 的 IP）" --> mtx
  pi -- "mTLS · Pi 主動連出" --> caddy
  caddy --> mtx
  pc -- "浮層 :8097 · 狀態 :8096" --> pi
  pc --> twitch
  phone -. "VPS 掛掉時：SRT 經家裡固定 IP" .-> pi
```

影像和 GPS 怎麼走、什麼時候會切換，寫在 [docs/architecture.md](docs/architecture.md)。

## 需要準備 / Requirements

- 一台有公網 IPv4 的 Linux VPS（Docker Engine 和 compose 外掛）
- 一台 Raspberry Pi 4（64 位元 Raspberry Pi OS、Docker），放在家裡
- 一台裝了 OBS 的 Windows PC（另外用 NOALBS 自動切換場景）
- 一個放在 Cloudflare 上的網域
- 一支裝了 Moblin 的 iPhone（GPS 另外用 OwnTracks）
- 選用：家裡第二條有固定 IP 的網路，VPS 掛掉時手機改推到家裡

## 開始 / Quick start

照 **[docs/setup.md](docs/setup.md)** 的順序做：Cloudflare → VPS → Pi → 路由器 → PC → 手機。每一步都寫了要填哪些值、要打什麼指令、怎麼確認做對了。

## 文件 / Documentation

| 文件 / Document | 內容 / Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 影像和 GPS 怎麼走、自動切換、隱私、安全設計 |
| [docs/setup.md](docs/setup.md) | 從零開始架設 |
| [docs/configuration.md](docs/configuration.md) | 每個設定值的說明和產生方式 |
| [docs/operations.md](docs/operations.md) | 日常使用、出狀況怎麼辦、還原、更新映像 |
| [docs/ci.md](docs/ci.md) | 每次推送自動跑的檢查（`tools/ci/run.sh`），以及 CD 的規劃 |
| [docs/latency.md](docs/latency.md) | 延遲拆解和量測方法 |
| [docs/decisions.md](docs/decisions.md) | 為什麼這樣設計（含「要不要推到 Docker Hub」） |
| [docs/tiles.md](docs/tiles.md) | 地圖圖資和 OpenStreetMap 的署名 |
| [pc/README.md](pc/README.md) | OBS、NOALBS、Windows 防火牆、Moblin、飯店備案 |

## 裡面有什麼 / What is inside

| 元件 / Component | 在哪裡 / Where | 做什麼 / For | 資料夾 / Folder |
|---|---|---|---|
| MediaMTX | VPS | 收手機推來的 SRT（平常走這裡） | `vps/mediamtx` |
| Caddy | VPS | `hub.<DOMAIN>`：mTLS，依用戶端憑證的 CN 放行推流狀態和 GPS；`gps.<DOMAIN>`：收 OwnTracks 的定位 | `vps/caddy` |
| gps-relay | VPS | GPS 定位暫存：只在記憶體，最多 60 分鐘，不寫磁碟 | `vps/gps-relay` |
| cloudflared | VPS | 管理用的 SSH 走 Cloudflare Tunnel + Access | `vps/cloudflared` |
| 防火牆、sshd | VPS | 只開 443/tcp、8890/udp 和 22/tcp（國家白名單 + 通道）；SSH 只用金鑰 | `vps/firewall`、`vps/sshd` |
| overlay（nginx） | Pi | OBS 浮層頁面（:8097）、MediaMTX 唯讀閘道、經 mTLS 讀 VPS 的狀態（:8096） | `pi/overlay` |
| gps | Pi | GPS 接收端：速度、距離、天氣、地名、地圖軌跡、隱私區 | `pi/gps` |
| srt-failover | Pi | VPS 掛掉時把 `srt.<DOMAIN>` 改指到家裡，恢復後改回 | `pi/srt-failover` |
| MediaMTX | Pi | 備援收流（跟 VPS 同一組推流帳密） | `pi/mediamtx` |
| cert-renew | Pi | mTLS 用戶端憑證到期前自動換新 | `pi/cert-renew`、`pi/systemd` |
| Uptime Kuma | Pi | 監控和 Email 通知 | `pi/uptime-kuma`、`pi/alerts` |
| OBS、NOALBS | Windows PC | 場景、依碼率自動切換場景、推到 Twitch | `pc/` |
| Moblin、OwnTracks | iPhone | 推流、送定位 | `pc/README.md` |
| 測試 | 自己的電腦、GitHub | 單元測試，和整套啟動起來的測試 | `tests/` |
| 工具 | 自己的電腦 | 產生設定檔、推送前的檢查、CI | `tools/` |

## 檢查 / Checks

每次推送，GitHub 都會跑 `tools/ci/run.sh`。在自己的電腦上跑的是同一支：

```sh
tools/ci/run.sh checks   # 檔案、設定檔、單元測試、有沒有秘密
tools/ci/run.sh stack    # 把整套在獨立的 Docker 網路上真的啟動起來，照平常的用法走一遍
```

不會碰到正在跑的服務。每一項在檢查什麼，看 [docs/ci.md](docs/ci.md)。

## English summary

- **Video:** Moblin on an iPhone pushes SRT to MediaMTX on a VPS. OBS at home pulls it from the VPS by IP and sends the program to Twitch. NOALBS switches scenes (IRL / low bitrate / BRB) from the bitrate it reads through the Pi.
- **Failover:** if the VPS goes down, `srt-failover` on the Pi points the DNS record `srt.<DOMAIN>` to a fixed-IP home line within about 24 seconds; the phone then pushes to a MediaMTX on the Pi with the same credentials. If only the line between home and the VPS is down, it waits 3 minutes first. The record moves back after the VPS has been healthy for 10 minutes.
- **GPS:** OwnTracks posts to the VPS, which keeps points in memory for at most 60 minutes. The Pi pulls them over mutual TLS and serves the overlays (speed, distance, weather, place, live map) with privacy zones.
- **Security:** the Pi only connects outward; the VPS opens 443/tcp, 8890/udp and an allowlisted 22/tcp; secrets live in `.env` files and 600 files on each machine, never in this repo.
- Docs are in Traditional Chinese; values in `<ANGLE_BRACKETS>` and `example.com` are placeholders.

## 安全 / Security

> [!WARNING]
> **不要把 `.env` 或任何填好真實值的檔案 commit 進來。** 帳密、token、金鑰、憑證、IP 和座標都只放在各台機器上（`.gitignore` 已經擋掉常見的檔名）。
> 推上去之前先跑 `tools/check-public.sh`，也可以用 `git config core.hooksPath tools/hooks` 讓每次 commit 自動檢查。
>
> **Never commit `.env` or any file with real values.** Run `tools/check-public.sh` before you push.

發現安全問題，請照 [SECURITY.md](SECURITY.md) 私下回報。
To report a vulnerability, see [SECURITY.md](SECURITY.md).

## 授權 / License

程式是 [MIT](LICENSE)。第三方元件各有自己的授權，見 [THIRD_PARTY.md](THIRD_PARTY.md)。跟 Twitch、Cloudflare、OBS 和上面提到的 App 都沒有關係。
The code is [MIT](LICENSE). Third-party parts have licenses of their own: [THIRD_PARTY.md](THIRD_PARTY.md). Not affiliated with Twitch, Cloudflare, OBS or the apps above.
