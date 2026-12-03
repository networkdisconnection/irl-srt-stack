# 地圖圖資

GPS 地圖浮層（`gps-map.html`）用 MapLibre GL 畫 Protomaps 的向量圖資。圖資是 PMTiles 檔，放在 Pi 上，浮層不連任何第三方。PMTiles 檔很大，**不放在 repo 裡**（`.gitignore` 擋掉了 `*.pmtiles`），要自己做。

## 做一份圖資（以台北為例）

1. 安裝 `pmtiles` 指令（go-pmtiles：到 GitHub 上 protomaps/go-pmtiles 的 Releases 下載）。
2. 到 Protomaps 的 builds 頁面（maps.protomaps.com/builds）找最新一天的完整圖資網址，格式是 `https://build.protomaps.com/<YYYYMMDD>.pmtiles`。
3. 只取你要的範圍（`--bbox` 是 西,南,東,北），不用下載整個地球：
   ```
   pmtiles extract https://build.protomaps.com/<YYYYMMDD>.pmtiles taipei.pmtiles \
     --bbox=121.45,24.96,121.67,25.13 --maxzoom=15
   ```
4. 放到 Pi：`/opt/stacks/overlay/html/tiles/taipei.pmtiles`（權限 644）。

## regions.json

`pi/overlay/html/tiles/regions.json` 列出有哪些圖資檔。地圖依目前的位置選第一個 `bbox` 包含它的區域，換區域時自動換圖資；不在任何區域裡時，浮層顯示 NO MAP DATA（軌跡照畫）。`bbox` 的順序是 `[西, 南, 東, 北]`（經度、緯度）。

```json
[
  { "name": "台北(範例)", "file": "taipei.pmtiles", "bbox": [121.45, 24.96, 121.67, 25.13] }
]
```

要去別的地方，就再做一份那裡的圖資，在陣列裡加一筆。

## 樣式和字型

- `map/style.json` 由 @protomaps/basemaps 5.7.2 的圖層定義產生，路名依地區選語言（例如台灣用繁體中文）。
- 樣式不從網路下載字型或圖示（`style.json` 沒有 `glyphs`、`sprite`）；路名用的字型清單寫在 `style.json` 的 `text-font`。

## OpenStreetMap 的署名（ODbL）

Protomaps 的圖資衍生自 OpenStreetMap，採用 ODbL 授權：

- 地圖上要標示「© OpenStreetMap contributors」。依 OSMF 的署名規範，簡短的「© OpenStreetMap」也可以；這個浮層的頁尾用的就是簡短寫法。
- 直播畫面上的連結點不到，所以請在頻道的說明或資訊欄放上 `https://www.openstreetmap.org/copyright`。
- 自己另外做的圖資或樣式，一樣要保留署名。

## 文件和範例裡用到的座標

範例和示範位置只用公開的地標（`tools/check-public.allow` 也是這份清單）：

| 地標 | 緯度, 經度 | 用在 |
|---|---|---|
| 台北車站 | 25.0478, 121.5170 | 地圖的示範位置和預設中心、隱私區的範例 |
| 台北 101 | 25.0340, 121.5645 | 隱私區的範例 |
