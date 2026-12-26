#!/usr/bin/env python3
"""
自架 GPS 接收端 v5.2 —— OwnTracks 進來,浮層出去。標準函式庫,零相依。

精確座標只存在這台機器上。對外只查天氣,而且查之前先把座標四捨五入到 0.1 度(約 11 公里)。
/gps 回給浮層的內容不含 lat/lon。
/map 是給 GPS 地圖浮層的:有座標和本次軌跡,但只給區網,進入隱私區時整包隱藏。
/pos 是給外部程式(例如你自己的網站)的:目前座標和今天的軌跡,只給區網而且要帶 POS_TOKEN。

v5 相對 v4 的變更(IRL 方案 B 第 2 階段:GPS 走 VPS):
  上游讀取  OwnTracks 改成直接 POST 到 VPS 上的暫存服務;這裡每 UPSTREAM_EVERY(5)秒經 hub
            (mTLS,用戶端憑證 CN=pi-gps)拉新的點,逾時 UPSTREAM_TIMEOUT(3)秒。拉回來的點交給
            跟本機 /pub 同一個 ingest():隱私區、錨點里程、速度、天氣、地名的處理完全相同
  合併來源  VPS 和本機 /pub(走 WireGuard 備援時)依 OwnTracks 的 tst 排序,tst 相同的只算一次;
            比目前最新一筆還舊的點照 v4 的規則略過,里程不會倒退或重算
  推流狀態  「本次距離」除了 Pi 的 MediaMTX,也看 VPS 的(MTX_VPS_URL,經 Pi nginx 的 :8096);
            VPS 那邊讀不到就當作沒在推,不影響 Pi 那邊的判斷
  連線狀態  hub 連不到、或暫存服務沒開時,只在狀態改變時記一行 log;本機 /pub 照常運作
  沒設上游  UPSTREAM_URL 和 MTX_VPS_URL 都空著時,行為跟 v4 完全一樣
  /pos、/gps、/map 的格式都不變

v5.1(方案 B 第 3 階段):
  CORS      不再回 Access-Control-Allow-Origin: *。只有 Origin 等於 CORS_ORIGINS 裡的來源(預設
            http://<PI_IP>:8097,OBS 浮層的來源)才回 ACAO,而且所有可跨來源的回應都帶
            Vary: Origin。區網裡的瀏覽器開到別的網頁,在背景 fetch /gps、/map 會被瀏覽器擋下。
            /pos 本來就不給 CORS,不變
  RTMP      PRISM 退役:.env 不再設 STREAM_KEY,MTX_PATHS 的預設值就只剩 irl(程式本來就會略過空值)

v5.2:
  網域檢查  /gps、/map 只收用 IP、localhost 或浮層的來源連進來的。惡意網頁可以把自己的網域改指到這台 Pi
            (DNS rebinding),瀏覽器就會當成同一個來源、把座標交給它;那時 Host 還是它的網域,回 403
  /pub      chunked 的主體這裡不會解,改回 411。以前會回「收到了」,其實什麼都沒存
            大到裝不下的數字當成沒有這個值,不會讓整筆失敗

v4 相對 v3 的變更:
  推流狀態  nginx-rtmp 退役,改讀 MediaMTX(透過 overlay 8097 的唯讀閘道),
            SRT(irl)和 RTMP(live/<金鑰>)兩條路徑任一條在推流就算「在推」
  本次距離  斷線重連不再歸零:離線超過 SESSION_GAP(預設 30 分鐘)再開播才算新的一場。
            行動網路上 SRT/RTMP 重連很頻繁,v3 每重連一次就把距離抹掉
  里程計算  改成「錨點」:離上一個錨點超過 max(5 m, 2 × 這筆的精度) 才累加並移動錨點。
            站著不動時的 GPS 飄移不會再被算成距離 —— OwnTracks 回報調密之後這點很重要
  亂序回報  比目前這筆還舊的定位(手機補送的排隊資料)不再把位置拉回去
  天氣查詢  同時只跑一個查詢,失敗後至少等 2 分鐘再試;回報調密之後不會狂打 Nominatim
  /map      新端點:座標(5 位小數)、航向、本次軌跡;PRIVACY_ZONES 裡的範圍整包隱藏
  合併      v3 之後在 Pi 上加的東西都保留:/pos 和今天的軌跡、略過補送的舊定位
            (比最新一筆還舊或不是今天的)。兩條軌跡各自獨立:今天的軌跡(TRACK,給 /pos)
            本地午夜清空,本次推流的軌跡(MAP_TRACK,給 /map)新的一場開播時清空。
            Pi 上那版還沒啟用的 SRT 判斷(MTX_URL 指向單一路徑、SESSION_GAP_MIN)
            由上面的「推流狀態」「本次距離」取代:MTX_URL 改成閘道的位址,SESSION_GAP 單位是秒

v3 相對 v2 的變更(都是 OWASP 掃描出來的):
  A01  /gps 除了「只給區網」之外,多一道可選的 READ_TOKEN,擋掉區網瀏覽器的順手撈取
  A01  priv() 認得 ::ffff:192.168.x.x,IPv6 環境下不會誤擋
  A02  帳密比對改用 hmac.compare_digest,不再是可計時的 ==
  A03  OwnTracks 送進來的每個數值都驗過型別與範圍才存
  A04  每個連線 20 秒逾時,避免慢速連線把執行緒佔滿
  A08  state.json 只讀回認得的欄位,被動過也不會混進輸出
  A09  認證失敗會留一行紀錄(只記 IP,不記路徑與內容)
  修正 儲存時先在鎖內快照,不會寫出撕裂的狀態
  新增 /gps 多回一個 has_fix,浮層不必再靠 lat 判斷有沒有定位

後續追加:
  地名改用 0.01 度查(天氣維持 0.1 度)—— 11 公里的網格分不出台北市和新北市
  收 vac(海拔自己的誤差),跟水平精度 acc 分開
  session_km:盯 nginx 統計,推流一開始歸零,跟 distance_km(今日)並存
  avg_kmh:用兩點距離除以時間差,取代手機那個兩筆之間會凍住的瞬時速度
  /pos:給外部程式(例如同一台機器上的其他網站)目前座標與今天的軌跡。
       只給私有網段、要帶 POS_TOKEN(Bearer),錯誤一律 403 且只記 IP。軌跡只在記憶體,
       跟今日距離同一個時間點清空,不寫進 state.json。/pub、/gps 的行為不變。
  修正 OwnTracks 補送的佇列:比最新一筆還舊、或不是今天的定位一律略過,
       不然幾週前在別的城市的點會蓋掉目前位置、地名和軌跡
"""
import base64, hmac, json, math, os, re, ssl, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from collections import deque
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT       = int(os.environ.get("PORT", "8098"))
USER       = os.environ.get("PUB_USER", "")
PASSWORD   = os.environ.get("PUB_PASS", "")
READ_TOKEN = os.environ.get("READ_TOKEN", "")               # 空 = 不檢查,只靠區網那道
POS_TOKEN  = os.environ.get("POS_TOKEN", "")                # 空 = 關掉 /pos
BIND       = os.environ.get("BIND", "0.0.0.0")
# v5.1:瀏覽器跨來源讀取只回給這些來源(逗號分隔;空 = 一律不回 CORS 標頭)。浮層都從 8097 載入。
CORS_ORIGINS = {o.strip().rstrip("/") for o in os.environ.get(
                    "CORS_ORIGINS", "http://PI_IP:8097").split(",") if o.strip()}
TZ_OFFSET  = int(os.environ.get("TZ_OFFSET_HOURS", "8"))    # 用來判斷「今天」
STATE_FILE = os.environ.get("STATE_FILE", "/data/state.json")
WX_TTL     = int(os.environ.get("WX_TTL", "600"))           # 天氣快取秒數
# 對外查詢前的座標模糊化。天氣和地名分開,因為兩者對精度的需求差很多:
#   天氣 0.1 度 ≈ 11 公里 —— 這個尺度上溫濕度和天氣型態沒什麼差別,夠粗也夠用
#   地名 0.01 度 ≈ 1.1 公里 —— 0.1 度的網格裝不下台北市(東西向才 20 公里出頭,
#        四面又被新北包住),台北車站會被算到中和、101 會被算到深坑。
WX_ROUND    = 1            # 查天氣用,1 ≈ 11 公里
GEO_ROUND   = 2            # 查地名用,2 ≈ 1.1 公里
REQ_TIMEOUT = 20           # 單一連線最久撐幾秒

# 「本次距離」用的:讀 MediaMTX 的路徑狀態,新的一場開播時把計數器和軌跡歸零。
# 走 overlay(8097)的唯讀閘道,不直接碰 MediaMTX 的 API(那個只綁 Pi 本機,
# 而且能改設定)。容器裡的 127.0.0.1 是容器自己,所以這裡用區網位址;
# 閘道的 allow 清單涵蓋 192.168.1.0/24 和 Docker 的 172.16.0.0/12。
MTX_URL     = os.environ.get("MTX_URL", "http://PI_IP:8097").rstrip("/")
STREAM_KEY  = os.environ.get("STREAM_KEY", "")   # PRISM 的串流金鑰;RTMP 路徑 = live/<金鑰>
MTX_PATHS   = [p.strip().strip("/") for p in os.environ.get(
                  "MTX_PATHS", "irl" + (",live/" + STREAM_KEY if STREAM_KEY else "")
              ).split(",") if p.strip().strip("/")]                  # 空 = 關掉這個功能
STATS_EVERY = int(os.environ.get("STATS_EVERY", "5"))
# 離線多久之後再開播,才算「新的一場」。比這短的中斷(換網路、切 App、
# 吃飯休息)都當成同一場,距離和軌跡接著算。
SESSION_GAP = int(os.environ.get("SESSION_GAP", "1800"))
# v5:VPS 上的 MediaMTX 也算(只有 irl 一條)。經 Pi nginx 的 :8096 讀,網址和 8097 的閘道一樣,
# 不需要另外的憑證。空 = 不看,跟 v4 一樣。
MTX_VPS_URL = os.environ.get("MTX_VPS_URL", "").strip().rstrip("/")

# v5:上游 = VPS 上的 GPS 暫存服務,經 hub.<DOMAIN>(mTLS)讀 /export?since=<序號>。
# 空 = 關掉,行為跟 v4 完全一樣。
UPSTREAM_URL     = os.environ.get("UPSTREAM_URL", "").strip()
UPSTREAM_CERT    = os.environ.get("UPSTREAM_CERT", "/mtls/pi-gps.crt")
UPSTREAM_KEY     = os.environ.get("UPSTREAM_KEY", "/mtls/pi-gps.key")
UPSTREAM_EVERY   = float(os.environ.get("UPSTREAM_EVERY", "5"))
UPSTREAM_TIMEOUT = float(os.environ.get("UPSTREAM_TIMEOUT", "3"))
UPSTREAM_BATCH   = 500        # 暫存服務一次最多回幾筆;回滿了就馬上再拉

# 距離累加的過濾條件
MIN_ACC   = 30.0     # 水平精度比這差(公尺)的定位:只更新顯示,不算距離、不進軌跡
MIN_STEP  = 5.0      # 錨點最少要移動這麼多(公尺),而且至少要是這筆精度的兩倍
MAX_STEP  = 300.0    # 超過這段距離、而且離上一個錨點超過 60 秒 = 中間有斷層,不算距離
MAX_KMH   = 200.0    # 隱含速度超過這個 = 定位跳點

# 軌跡:/pos 的「今天的軌跡」和 /map 的「本次推流的軌跡」用同一組條件
TRACK_ACC   = 30.0   # 精度比這差(公尺)的定位不進軌跡
TRACK_MAX   = int(os.environ.get("TRACK_MAX", "2000"))   # 軌跡最多留幾個點(留最新的,約 30~40 公里)
TRACK_STEP  = 10.0   # 軌跡點之間至少隔幾公尺

# GPS 地圖(/map)用的
MAP_DIGITS  = 5      # 座標小數位數:5 ≈ 1.1 公尺,地圖放大到 17 級也不會鋸齒
WX_RETRY    = 120    # 天氣/地名查詢失敗後,至少隔幾秒再試


def parse_zones(s):
    """PRIVACY_ZONES="緯度,經度,半徑公尺;緯度,經度,半徑公尺" → [(lat, lon, r), ...]
    格式錯的那一段直接丟掉並在啟動時印出來,不會讓整個程式起不來。"""
    zones = []
    for part in (s or "").split(";"):
        part = part.strip()
        if not part:
            continue
        try:
            la, lo, r = (float(x) for x in part.split(","))
            if -90 <= la <= 90 and -180 <= lo <= 180 and 50 <= r <= 50000:
                zones.append((la, lo, r))
                continue
        except ValueError:
            pass
        print(f"[zones] 看不懂這一段,略過:{part[:40]!r}", file=sys.stderr, flush=True)
    return zones

# 例:PRIVACY_ZONES="25.0478,121.5170,600;25.0340,121.5645,400"(台北車站、台北 101)
# 圓心不要剛好放在家門口(偏個一兩百公尺),半徑建議 500 公尺以上 ——
# 否則從軌跡進出圓圈的位置,就能反推出圓心。
ZONES = parse_zones(os.environ.get("PRIVACY_ZONES", ""))

LOCK = threading.Lock()
FIELDS = ("lat","lon","speed_kmh","avg_kmh","alt","vac","acc","batt","ts","day",
          "distance_m","session_m","weather","weather_at","place","is_day")
STATE = {"lat":None,"lon":None,"speed_kmh":0.0,"avg_kmh":None,"alt":None,"vac":None,
         "acc":None,"batt":None,"ts":0,"day":"","distance_m":0.0,"session_m":0.0,
         "weather":None,"weather_at":0,"place":None,"is_day":None}

# 只放記憶體、不寫進 state.json 的東西:兩條軌跡、航向、里程錨點。只在 LOCK 裡動。
# 程式重開時軌跡從頭開始 —— 換來的是磁碟上永遠不會留下行走路線。
TRACK     = []                                   # [(lon, lat, tst), ...] 今天的軌跡(/pos),本地午夜清空
MAP_TRACK = deque(maxlen=TRACK_MAX)              # [(lat, lon), ...] 本次推流的軌跡(/map),新的一場清空
MAP    = {"heading": None, "session": 1}         # session 每次歸零 +1,浮層靠它清掉舊軌跡
ANCHOR = {"lat": None, "lon": None, "ts": 0}     # 里程錨點(見 ingest)
WX     = {"busy": False, "tried": 0.0}           # 天氣/地名查詢的節流狀態


# ── 小工具 ────────────────────────────────────────────────────────────
def local_day():
    return (datetime.now(timezone.utc) + timedelta(hours=TZ_OFFSET)).strftime("%Y-%m-%d")

def day_of(ts):
    """某個 epoch 秒數在本地時區是哪一天,跟 local_day() 同一個格式。"""
    return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=TZ_OFFSET)).strftime("%Y-%m-%d")

def fnum(v, lo=None, hi=None):
    """轉成 float,不是數字或超出範圍就回 None。bool 不算數字。"""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(f):          return None
    if lo is not None and f < lo:     return None
    if hi is not None and f > hi:     return None
    return f

def load():
    try:
        with open(STATE_FILE) as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            # 只讀回認得的欄位,檔案被改過也不會多帶東西出去
            STATE.update({k: v for k, v in raw.items() if k in FIELDS})
    except Exception:
        pass
    if STATE.get("day") != local_day():
        STATE["day"] = local_day()
        STATE["distance_m"] = 0.0
    if not STATE.get("weather"):
        STATE["weather_at"] = 0        # 沒有快取就別讓 TTL 擋住第一次查詢
    ts = STATE.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts > time.time() + 600:
        STATE["ts"] = 0                # 存檔裡是未來時間或不是數字:不清掉的話,之後每筆定位都會被擋掉

def save():
    try:
        with LOCK:
            snap = dict(STATE)         # 先在鎖內快照,再慢慢寫檔
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snap, f)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass

def haversine(la1, lo1, la2, lo2):
    R, r = 6371000.0, math.pi / 180
    dla, dlo = (la2 - la1) * r, (lo2 - lo1) * r
    s = math.sin(dla/2)**2 + math.cos(la1*r) * math.cos(la2*r) * math.sin(dlo/2)**2
    return 2 * R * math.asin(math.sqrt(s))

def bearing(la1, lo1, la2, lo2):
    """從第一點看第二點的方位角,0 = 正北,順時針,0~359。"""
    r = math.pi / 180
    y = math.sin((lo2 - lo1) * r) * math.cos(la2 * r)
    x = (math.cos(la1 * r) * math.sin(la2 * r)
         - math.sin(la1 * r) * math.cos(la2 * r) * math.cos((lo2 - lo1) * r))
    return round((math.degrees(math.atan2(y, x)) + 360) % 360)

def in_zone(lat, lon):
    return any(haversine(lat, lon, zl, zo) <= zr for zl, zo, zr in ZONES)

def reset_session(why):
    """新的一場:本次距離歸零、本次軌跡清空、錨點重設。呼叫端不要拿著 LOCK。
    今天的軌跡(/pos)不受影響,它只在本地午夜清空。"""
    with LOCK:
        STATE["session_m"] = 0.0
        MAP_TRACK.clear()
        ANCHOR.update(lat=None, lon=None, ts=0)
        MAP["session"] += 1
    print(f"[session] {why},本次距離與軌跡歸零", file=sys.stderr, flush=True)
    save()


# ── 天氣 / 地名(唯一會對外的地方) ───────────────────────────────────
def refresh_weather(lat, lon):
    """座標先模糊到 0.1 度(約 11 公里)再送出去;天氣和地名用同一組模糊座標。"""
    rlat, rlon = round(lat, WX_ROUND), round(lon, WX_ROUND)
    q = urllib.parse.urlencode({
        "latitude": rlat, "longitude": rlon,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "wind_speed_10m,weather_code,is_day",
        "timezone": "auto",
    })
    try:
        with urllib.request.urlopen("https://api.open-meteo.com/v1/forecast?" + q, timeout=8) as r:
            cur = json.load(r)["current"]
        wx = {
            "temp":  fnum(cur.get("temperature_2m"), -90, 60),
            "feels": fnum(cur.get("apparent_temperature"), -90, 80),
            "hum":   fnum(cur.get("relative_humidity_2m"), 0, 100),
            "wind":  fnum(cur.get("wind_speed_10m"), 0, 500),
            "code":  int(cur.get("weather_code", 0)),
        }
        if wx["temp"] is not None:
            with LOCK:
                STATE["weather"] = wx
                STATE["is_day"] = bool(cur.get("is_day", 1))
                STATE["weather_at"] = time.time()
    except Exception:
        pass
    # 反查地名:zoom=10 只到城市層級。Nominatim 規定要帶 User-Agent、每秒最多 1 次。
    # 這裡用 GEO_ROUND 而不是 WX_ROUND —— 11 公里的網格分不出台北市和新北市。
    try:
        glat, glon = round(lat, GEO_ROUND), round(lon, GEO_ROUND)
        gq = urllib.parse.urlencode({"lat": glat, "lon": glon, "format": "json",
                                     "zoom": 10, "accept-language": "zh-TW,zh,en"})
        req = urllib.request.Request(
            "https://nominatim.openstreetmap.org/reverse?" + gq,
            headers={"User-Agent": "irl-overlay/1.0 (self-hosted OBS overlay)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            a = json.load(r).get("address", {})
        place = next((a[k] for k in ("city","town","municipality","county",
                                     "state_district","state") if a.get(k)), None)
        if isinstance(place, str):
            place = place[:40]
        else:
            place = None
        with LOCK:
            STATE["place"] = place
    except Exception:
        pass

def maybe_refresh_weather(lat, lon):
    """天氣快取過期才查;同時只跑一個查詢,失敗後至少隔 WX_RETRY 秒再試。
    OwnTracks 回報調密之後(開車時可能一兩秒一筆),沒有這道節流就會
    同時開出一堆執行緒去打 Nominatim —— 它的規定是每秒最多 1 次。"""
    now = time.time()
    with LOCK:
        due = (now - (STATE["weather_at"] or 0) > WX_TTL
               and now - WX["tried"] > WX_RETRY and not WX["busy"])
        if due:
            WX["busy"], WX["tried"] = True, now
    if due:
        def job():
            try:
                refresh_weather(lat, lon)
            finally:
                with LOCK:
                    WX["busy"] = False
        threading.Thread(target=job, daemon=True).start()


# ── 盯著推流狀態,決定「本次距離」何時歸零 ─────────────────────────────
def path_ready(name, base=None):
    """MediaMTX 這條路徑有沒有人在推。True / False;讀不到就丟例外。
    404 當成「沒在推」:路徑沒設定,或 MediaMTX 沒開(閘道把 502 轉成 404)。
    base 沒給就是 Pi 的閘道(MTX_URL),跟 v4 一樣;v5 用它讀 VPS 的(MTX_VPS_URL)。"""
    url = f"{base or MTX_URL}/v3/paths/get/{urllib.parse.quote(name, safe='/')}"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return bool(json.load(r).get("ready"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise

def watch_stream():
    """讀 MediaMTX 的路徑狀態,新的一場開播時把本次距離和軌跡歸零。

    「新的一場」= 離線超過 SESSION_GAP 秒之後又開始推流。手機換網路、切 App、
    SRT 和 RTMP 互換這類短暫中斷,都算同一場。
    只讀,不寫;讀不到(閘道或 Pi 網路有狀況)時維持原狀 —— 寧可少歸零一次,
    也不要把走到一半的距離抹掉。
    """
    last_live = None    # 最後一次看到「有在推流」的時間
    first     = True    # 服務啟動時若已經在推流,不要把進行中的場次歸零
    while True:
        time.sleep(STATS_EVERY)
        try:
            live = any(path_ready(p) for p in MTX_PATHS)     # 任一條在推就算
        except Exception:
            continue
        # v5:Pi 那邊沒在推時,再看 VPS 的 irl。讀不到(hub 或 Pi nginx 有狀況)就當作沒在推,
        # 不影響上面 Pi 那邊的判斷 —— hub 連不到時,結果跟 v4 一樣。
        if not live and MTX_VPS_URL:
            try:
                live = path_ready("irl", MTX_VPS_URL)
            except Exception:
                pass
        now = time.time()
        if live:
            if not first and (last_live is None or now - last_live > SESSION_GAP):
                reset_session("偵測到新的一場推流")
            last_live = now
        first = False


# ── 收定位 ────────────────────────────────────────────────────────────
def ingest(p):
    if not isinstance(p, dict) or p.get("_type") != "location":
        return
    lat = fnum(p.get("lat"), -90, 90)
    lon = fnum(p.get("lon"), -180, 180)
    if lat is None or lon is None:
        return
    # acc 是「水平」精度,alt 的誤差在 vac。兩者意義不同,不要混用。
    # OwnTracks 只在數值非零時才帶這些欄位,所以 vac 可能不存在。
    acc  = fnum(p.get("acc"), 0, 100000)
    acc  = 999.0 if acc is None else acc
    vac  = fnum(p.get("vac"), 0, 10000)
    vel  = fnum(p.get("vel"), 0, 400) or 0.0          # OwnTracks 的 vel 單位就是 km/h
    alt  = fnum(p.get("alt"), -500, 12000)
    batt = fnum(p.get("batt"), 0, 100)
    tst  = fnum(p.get("tst"), 0, 4102444800)
    cog  = fnum(p.get("cog"), 0, 360)                 # 行進方向(度),iOS 才有,移動中才準

    # 手機時間比 Pi 快十分鐘以上 = 時間不可信,改用收到的時間。
    # 不然一筆未來時間進來,之後每一筆都會被下面的「比目前還舊」擋掉。
    if tst and tst > time.time() + 600:
        tst = None
    now = int(tst if tst else time.time())

    with LOCK:
        if STATE["day"] != local_day():
            STATE["day"] = local_day()
            STATE["distance_m"] = 0.0
            TRACK.clear()                     # 今天的軌跡跟今日距離一起歸零
        # OwnTracks 連不上時會把定位排隊,連上後一次補送;佇列裡可能有好幾週前在別的城市的點。
        # 比已收到的最新一筆還舊(順序顛倒),或根本不是今天的:不蓋掉目前位置,也不進距離和軌跡。
        if (STATE["ts"] and now < STATE["ts"]) or day_of(now) != STATE["day"]:
            return
        good = acc <= MIN_ACC
        if good:
            # ── 里程:錨點法 ──
            # 新的定位要離「錨點」超過 max(5 m, 2 × 這筆的精度) 才算真的有移動:
            # 累加這段距離,錨點移過來。站著不動時,定位在錨點附近的誤差圈內
            # 跳來跳去,不會累積 —— v3 是每兩筆之間超過 5 公尺就算,回報一調密,
            # 光站著講話就會自己長出好幾百公尺。錨點和新定位各自有誤差,
            # 兩者的差距常常超過一倍精度,所以門檻用兩倍。
            if ANCHOR["lat"] is None:
                ANCHOR.update(lat=lat, lon=lon, ts=now)
            else:
                d   = haversine(ANCHOR["lat"], ANCHOR["lon"], lat, lon)
                dt  = now - ANCHOR["ts"]
                kmh = d / dt * 3.6 if dt > 0 else math.inf
                if d >= max(MIN_STEP, 2 * acc):
                    # 距離很長又隔很久 = 中間沒有資料(進捷運、App 被關),路線未知,不算
                    if kmh <= MAX_KMH and (d <= MAX_STEP or dt <= 60):
                        STATE["distance_m"] += d      # 今日累計,本地午夜歸零
                        STATE["session_m"]  += d      # 本次累計,新的一場開播時歸零
                        # 區間平均速度:這段距離 ÷ 這段時間。手機的 vel 是定位那一刻
                        # 的瞬時值,兩筆之間是凍住的,停紅燈那一筆會讓它卡在 0 很久。
                        STATE["avg_kmh"] = kmh if 2 <= dt <= 900 else None
                    else:
                        STATE["avg_kmh"] = None
                    MAP["heading"] = bearing(ANCHOR["lat"], ANCHOR["lon"], lat, lon)
                    ANCHOR.update(lat=lat, lon=lon, ts=now)
                elif dt >= 30:
                    # 錨點 30 秒以上沒動:速度 = 離錨點多遠 ÷ 多久,站著不動時趨近 0
                    STATE["avg_kmh"] = kmh if dt <= 900 else 0.0
            # ── 本次推流的軌跡(/map):跟上一個軌跡點至少隔 TRACK_STEP 公尺 ──
            if not MAP_TRACK or haversine(MAP_TRACK[-1][0], MAP_TRACK[-1][1], lat, lon) >= TRACK_STEP:
                MAP_TRACK.append((lat, lon))
        if cog is not None and vel >= 5:
            MAP["heading"] = round(cog) % 360   # 移動中,手機給的方向比兩點推算即時
        if good or STATE["lat"] is None:
            STATE["lat"], STATE["lon"] = lat, lon
        STATE["speed_kmh"] = vel
        STATE["alt"]  = alt
        STATE["vac"]  = vac
        STATE["acc"]  = acc
        STATE["batt"] = batt
        STATE["ts"]   = now
        # ── 今天的軌跡(/pos):精度 ≤ TRACK_ACC、離上一點 ≥ TRACK_STEP 公尺,留最新的 TRACK_MAX 點 ──
        if acc <= TRACK_ACC and (not TRACK or haversine(TRACK[-1][1], TRACK[-1][0], lat, lon) >= TRACK_STEP):
            TRACK.append((round(lon, 6), round(lat, 6), now))
            if len(TRACK) > TRACK_MAX:
                del TRACK[:len(TRACK) - TRACK_MAX]
    save()
    maybe_refresh_weather(lat, lon)


def ingest_merged(p):
    """v5:有上游時,本機 /pub 和 VPS 拉回來的點都從這裡進 ingest()。
    tst 不比目前最新一筆還新的跳過:tst 相同 = 已經處理過的同一點(兩個來源各送一次、
    OwnTracks 重送、暫存服務重啟後從頭拉),比較舊的 ingest() 本來就會略過 ——
    里程不會倒退,也不會重算。沒有 tst 的點照 ingest() 原本的規則用收到的時間。"""
    tst = fnum(p.get("tst"), 0, 4102444800) if isinstance(p, dict) else None
    if tst is not None:
        with LOCK:
            last = STATE["ts"]
        if last and tst <= last:
            return
    ingest(p)


def upstream_fetch(ctx, since):
    url = f"{UPSTREAM_URL}?since={int(since)}"
    with urllib.request.urlopen(url, timeout=UPSTREAM_TIMEOUT, context=ctx) as r:
        d = json.load(r)
    if not (isinstance(d, dict) and isinstance(d.get("points"), list)
            and isinstance(d.get("latest"), int) and not isinstance(d.get("latest"), bool)):
        raise ValueError("unexpected answer")
    return d


def pull_upstream():
    """每 UPSTREAM_EVERY 秒經 hub(mTLS)向 VPS 的暫存服務拉序號比 since 大的點。
    · 依 OwnTracks 的 tst 排序後交給 ingest_merged(),跟本機 /pub 同一套處理
    · 暫存服務重啟過(boot 變了)或最新序號比 since 小:從 0 重拉,靠 tst 規則避免重複
    · 連不到時只在狀態改變時記一行 log;本機 /pub 完全不受影響
    log 只寫狀態和筆數,不寫座標。"""
    try:
        ctx = ssl.create_default_context()
        ctx.load_cert_chain(UPSTREAM_CERT, UPSTREAM_KEY)
    except Exception as e:
        print(f"[upstream] 用戶端憑證讀不到({type(e).__name__}),上游讀取關閉;本機 /pub 照常",
              file=sys.stderr, flush=True)
        return
    since, boot, ok = 0, None, None          # ok:None = 還沒試過,True / False = 上一次的結果
    while True:
        t0 = time.monotonic()
        full = False
        try:
            d = upstream_fetch(ctx, since)
            if d.get("boot") != boot or d["latest"] < since:
                if boot is not None:
                    print("[upstream] 暫存服務重新啟動過,序號從頭拉", file=sys.stderr, flush=True)
                boot = d.get("boot")
                if since:                     # 這次是用舊序號問的,答案可能不完整:從 0 再問一次
                    since = 0
                    d = upstream_fetch(ctx, since)
            pts = [it for it in d["points"]
                   if isinstance(it, dict) and isinstance(it.get("seq"), int) and isinstance(it.get("p"), dict)]
            for it in sorted(pts, key=lambda it: (fnum(it["p"].get("tst")) or 0, it["seq"])):
                ingest_merged(it["p"])
            if pts:
                since = max(since, max(it["seq"] for it in pts))
            full = len(d["points"]) >= UPSTREAM_BATCH
            if ok is not True:
                print("[upstream] " + ("已恢復連線" if ok is False else "已連上") + " VPS 的暫存服務",
                      file=sys.stderr, flush=True)
            ok = True
        except Exception as e:
            if ok is not False:
                print(f"[upstream] 連不到 VPS 的暫存服務({type(e).__name__});恢復時再記一行,本機 /pub 照常",
                      file=sys.stderr, flush=True)
            ok = False
        if not full:
            time.sleep(max(0.0, UPSTREAM_EVERY - (time.monotonic() - t0)))


def map_view():
    """/map 的內容。在隱私區裡時只回「隱藏中」,座標、方向、軌跡一概不給。"""
    with LOCK:
        lat, lon, ts = STATE["lat"], STATE["lon"], STATE["ts"]
        track = list(MAP_TRACK)
        avg = STATE["avg_kmh"]
        o = {"session": MAP["session"], "heading": MAP["heading"], "acc": STATE["acc"],
             "kmh": round(avg if avg is not None else (STATE["speed_kmh"] or 0.0), 1),
             "session_km": round(STATE["session_m"] / 1000, 3)}
    age = max(0, int(time.time() - ts)) if ts else None   # 手機時間略快時不會出現負數
    if lat is None:
        return {"has_fix": False, "hidden": False, "session": o["session"], "age": age}
    if in_zone(lat, lon):
        return {"has_fix": True, "hidden": True, "session": o["session"], "age": age}
    k = MAP_DIGITS
    o.update(has_fix=True, hidden=False, age=age, lat=round(lat, k), lon=round(lon, k))
    # 軌跡:隱私區裡的點不給,並在那裡斷開 —— 不會畫出一條穿過隱私區的直線
    segs, cur = [], []
    for la, lo in track:
        if ZONES and in_zone(la, lo):
            if cur:
                segs.append(cur)
                cur = []
            continue
        cur.append([round(lo, k), round(la, k)])        # GeoJSON 的順序是 [經度, 緯度]
    if cur:
        segs.append(cur)
    o["track"] = segs
    return o


def is_private(ip):
    """socket 上的對端位址,不看任何 X-Forwarded-For —— 那是可以偽造的。"""
    if ip.startswith("::ffff:"):          # IPv4-mapped IPv6
        ip = ip[7:]
    if ip in ("127.0.0.1", "::1"):
        return True
    parts = ip.split(".")
    if len(parts) != 4 or not all(x.isdigit() and len(x) <= 3 for x in parts):
        return False
    a, b = int(parts[0]), int(parts[1])
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or a == 127


ADDRESS = re.compile(r"(\d{1,3}(\.\d{1,3}){3}|\[[0-9A-Fa-f:.]+\]|localhost)(:\d+)?", re.I)
OVERLAY = {o.split("://", 1)[-1].rsplit(":", 1)[0].lower() for o in CORS_ORIGINS}      # 浮層的來源用的名稱

def host_ok(host):
    """v5.2:Host 是 IP、localhost 或浮層的來源才收。瀏覽器一定會帶 Host,沒帶的不是瀏覽器。"""
    return not host or bool(ADDRESS.fullmatch(host)) or host.rsplit(":", 1)[0].lower() in OVERLAY


# ── HTTP ──────────────────────────────────────────────────────────────
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQ_TIMEOUT                 # StreamRequestHandler 會套到 socket 上
    server_version = "gps"
    sys_version = ""

    def log_message(self, *a):            # 不要把座標或路徑寫進 log
        pass

    def deny(self, code, ip):
        print(f"[deny] {code} from {ip}", file=sys.stderr, flush=True)

    def _send(self, code, body=b"", ctype="application/json", cors=True):
        # 4xx 時請求主體可能還沒讀完,keep-alive 會對不齊,直接收掉這條連線
        if code >= 400:
            self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if cors:                              # /pos 只給伺服器對伺服器,不給瀏覽器跨來源讀
            self._cors()
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _authed(self):
        if not USER and not PASSWORD:
            return True
        h = self.headers.get("Authorization", "")
        if not h.startswith("Basic "):
            return False
        try:
            u, _, p = base64.b64decode(h[6:]).decode().partition(":")
        except Exception:
            return False
        # 兩邊都比完才回傳,不讓回應時間洩漏是帳號錯還是密碼錯
        # 先轉 bytes:compare_digest 收到非 ASCII 的 str 會直接丟例外
        ok_u = hmac.compare_digest(u.encode(), USER.encode())
        ok_p = hmac.compare_digest(p.encode(), PASSWORD.encode())
        return ok_u and ok_p

    def _token_ok(self):
        if not READ_TOKEN:
            return True
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        return hmac.compare_digest((q.get("t") or [""])[0].encode(), READ_TOKEN.encode())

    def _cors(self):
        """v5.1:只對 CORS_ORIGINS 裡的來源回 ACAO(原樣回那個來源);其他來源、沒帶 Origin 的請求都不回。
        回應跟著 Origin 變,所以一律加 Vary: Origin。回傳有沒有放行。"""
        self.send_header("Vary", "Origin")
        origin = self.headers.get("Origin", "")
        if origin and origin in CORS_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            return True
        return False

    def do_OPTIONS(self):
        self.send_response(204)
        if self._cors():
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path.rstrip("/") != "/pub":
            return self._send(404, b'{"error":"not found"}')
        if not self._authed():
            self.deny(401, self.client_address[0])
            self.close_connection = True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="gps"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.headers.get("Transfer-Encoding"):      # 不會解 chunked:拒收,手機會再送一次
            return self._send(411, b'{"error":"length required"}')
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, b'{"error":"bad length"}')
        if n < 0 or n > 65536:
            return self._send(413, b'{"error":"too large"}')
        try:
            p = json.loads(self.rfile.read(n) or b"{}")
            # 有上游時兩個來源用同一條「tst 只算一次」的規則;沒有上游時跟 v4 完全一樣
            ingest_merged(p) if UPSTREAM_URL else ingest(p)
        except Exception:
            return self._send(400, b'{"error":"bad json"}')
        return self._send(200, b"[]")        # OwnTracks 期待一個陣列

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        if path == "/health":
            return self._send(200, b'{"ok":true}')
        if path == "/pos":
            return self.pos()
        if path not in ("/gps", "/map"):
            return self._send(404, b'{"error":"not found"}')
        # 第一道:只回給區網。tunnel 或埠轉發設錯時,外面拿到的是 403。
        if not is_private(self.client_address[0]):
            self.deny(403, self.client_address[0])
            return self._send(403, b'{"error":"lan only"}')
        # 第二道:惡意網頁把自己的網域改指到這裡(見 host_ok)。
        if not host_ok(self.headers.get("Host", "")):
            self.deny(403, self.client_address[0])
            return self._send(403, b'{"error":"bad host"}')
        # 第三道:區網裡的瀏覽器開到惡意網頁,也不能靠 CORS 順手撈走這份資料。
        if not self._token_ok():
            self.deny(403, self.client_address[0])
            return self._send(403, b'{"error":"bad token"}')

        if path == "/map":
            return self._send(200, json.dumps(map_view(), separators=(",", ":")).encode())

        with LOCK:
            o = dict(STATE)
        has_fix = o.get("lat") is not None
        o.pop("lat", None)
        o.pop("lon", None)                   # 精確座標不出這台機器
        o["has_fix"] = has_fix
        o["distance_km"] = round(o.pop("distance_m", 0.0) / 1000, 3)   # 今日
        o["session_km"]  = round(o.pop("session_m",  0.0) / 1000, 3)   # 本次推流
        o["age"] = max(0, int(time.time() - o["ts"])) if o.get("ts") else None
        return self._send(200, json.dumps(o).encode())


    def pos(self):
        """外部程式用:目前座標、精度、時間和今天的軌跡。

        跟 /gps 一樣只看 socket 上的對端位址;另外一定要帶 POS_TOKEN,沒設 POS_TOKEN 時整個關掉。
        """
        ip = self.client_address[0]
        if not is_private(ip):
            self.deny(403, ip)
            return self._send(403, b'{"error":"lan only"}', cors=False)
        h = self.headers.get("Authorization", "")
        got = h[7:] if h.startswith("Bearer ") else ""
        if not POS_TOKEN or not hmac.compare_digest(got.encode(), POS_TOKEN.encode()):
            self.deny(403, ip)
            return self._send(403, b'{"error":"bad token"}', cors=False)
        with LOCK:
            o = {"lat": STATE["lat"], "lon": STATE["lon"], "acc": STATE["acc"],
                 "tst": STATE["ts"] or None, "track": [[lo, la, t] for lo, la, t in TRACK]}
        return self._send(200, json.dumps(o).encode(), cors=False)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        """對方提前斷線或逾時是常態,別把整串 traceback 灌進 log。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            return
        print(f"[err] {type(exc).__name__} from {client_address[0]}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    load()
    if MTX_PATHS or MTX_VPS_URL:
        threading.Thread(target=watch_stream, daemon=True).start()
    if UPSTREAM_URL:
        threading.Thread(target=pull_upstream, daemon=True).start()
    # 路徑名稱裡有 RTMP 金鑰,啟動訊息只印條數,不印名稱
    print(f"gps v5.2 on {BIND}:{PORT}  cors={','.join(sorted(CORS_ORIGINS)) or 'off'}  auth={'on' if USER else 'OFF'}  "
          f"token={'on' if READ_TOKEN else 'off'}  pos={'on' if POS_TOKEN else 'off'}  tz=UTC+{TZ_OFFSET}  "
          f"session={'%d paths via %s' % (len(MTX_PATHS), MTX_URL) if MTX_PATHS else 'off'}  "
          f"privacy_zones={len(ZONES)}  "
          f"upstream={'on every %gs' % UPSTREAM_EVERY if UPSTREAM_URL else 'off'}  "
          f"vps_stream={'on' if MTX_VPS_URL else 'off'}", flush=True)
    Server((BIND, PORT), H).serve_forever()
