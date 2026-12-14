import os
import time
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests

# --- KONFİQURASİYA ---
CAP_API_KEY = os.getenv("CAP_API_KEY", "").strip()
CAP_IDENTIFIER = os.getenv("CAP_IDENTIFIER", "").strip()
CAP_PASSWORD = os.getenv("CAP_PASSWORD", "").strip()

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() == "true"
BASE_URL = (
    "https://api-capital.backend-capital.com"
    if LIVE_TRADING
    else "https://demo-api-capital.backend-capital.com"
)

GOLD_EPIC = os.getenv("GOLD_EPIC", "GOLD").strip()
TRADE_SIZE = float(os.getenv("TRADE_SIZE", "0.02"))
CANDLE_RESOLUTION = os.getenv("CANDLE_RESOLUTION", "MINUTE").strip()

TARGET_PROFIT_USD = float(os.getenv("TARGET_PROFIT_USD", "0.06"))
MIN_TARGET_PROFIT_USD = float(os.getenv("MIN_TARGET_PROFIT_USD", "0.01"))
EFFECTIVE_TARGET_USD = max(TARGET_PROFIT_USD, MIN_TARGET_PROFIT_USD)

MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "1"))
COUNT_ALL_POSITIONS = os.getenv("COUNT_ALL_POSITIONS", "true").lower() == "true"

SL_ATR_MULT = float(os.getenv("SL_ATR_MULT", "1.0"))
MIN_STOP_LOSS = float(os.getenv("MIN_STOP_LOSS", "1.0"))
TP_ATR_MULT = float(os.getenv("TP_ATR_MULT", "1.6"))
MIN_PROFIT_DIST = float(os.getenv("MIN_PROFIT_DIST", "1.2"))

SL_COOLDOWN_SEC = int(os.getenv("SL_COOLDOWN_SEC", "45"))

# Tez-tez giriş üçün VWAP + Lokal Geriçəkilmə parametrləri
VWAP_LOOKBACK = int(os.getenv("VWAP_LOOKBACK", "60"))
VWAP_PULLBACK_ATR = float(os.getenv("VWAP_PULLBACK_ATR", "1.50"))

# Dəstək / Dirənc qoruma parametrləri
SR_LOOKBACK = int(os.getenv("SR_LOOKBACK", "20"))
SR_BUFFER_ATR = float(os.getenv("SR_BUFFER_ATR", "0.20"))

LOOP_INTERVAL_SEC = int(os.getenv("LOOP_INTERVAL_SEC", "20"))

_state_lock = threading.Lock()
_tracked_positions = {}
_last_sl_timestamp = 0.0


def create_session():
    url = f"{BASE_URL}/api/v1/session"
    headers = {
        "X-CAP-API-KEY": CAP_API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "identifier": CAP_IDENTIFIER,
        "password": CAP_PASSWORD,
        "encryptedPassword": False,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=15)
    resp.raise_for_status()
    cst = resp.headers.get("CST")
    sec_token = resp.headers.get("X-SECURITY-TOKEN")
    if not cst or not sec_token:
        raise RuntimeError("Sessiya tokenləri alınmadı (CST / X-SECURITY-TOKEN).")
    return {
        "X-CAP-API-KEY": CAP_API_KEY,
        "CST": cst,
        "X-SECURITY-TOKEN": sec_token,
        "Content-Type": "application/json",
    }


def get_open_positions(auth_headers):
    url = f"{BASE_URL}/api/v1/positions"
    resp = requests.get(url, headers=auth_headers, timeout=15)
    resp.raise_for_status()
    return resp.json().get("positions", [])


def close_position(auth_headers, deal_id, direction, size):
    del_url = f"{BASE_URL}/api/v1/positions/{deal_id}"
    resp = requests.delete(del_url, headers=auth_headers, timeout=15)
    if resp.status_code in (200, 201, 204):
        print(f"[BAĞLANDI - DELETE] DealID: {deal_id}")
        return True

    print(f"[XƏBƏRDARLIQ] DELETE uğursuz oldu ({resp.status_code}): {resp.text}")

    close_dir = "SELL" if direction == "BUY" else "BUY"
    fallback_url = f"{BASE_URL}/api/v1/positions/otc/close"
    payload = {
        "dealId": deal_id,
        "direction": close_dir,
        "size": size,
    }
    fb_resp = requests.post(fallback_url, json=payload, headers=auth_headers, timeout=15)
    if fb_resp.status_code in (200, 201):
        print(f"[BAĞLANDI - FALLBACK] DealID: {deal_id}")
        return True

    print(f"[XƏTA] Fallback bağlama da uğursuz oldu ({fb_resp.status_code}): {fb_resp.text}")
    return False


def get_candles(auth_headers, epic, resolution, count=100):
    url = f"{BASE_URL}/api/v1/prices/{epic}"
    params = {"resolution": resolution, "max": count}
    resp = requests.get(url, headers=auth_headers, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json().get("prices", [])


def calc_vwap(candles, lookback=60):
    window = candles[-lookback:] if len(candles) >= lookback else candles
    if not window:
        return 0.0

    num = 0.0
    den = 0.0
    for c in window:
        high = float(c["highPrice"]["bid"])
        low = float(c["lowPrice"]["bid"])
        close = float(c["closePrice"]["bid"])
        typical_price = (high + low + close) / 3.0
        vol = float(c.get("lastTradedVolume") or 0.0)
        weight = vol if vol > 0 else 1.0
        num += typical_price * weight
        den += weight

    return num / den if den > 0 else float(window[-1]["closePrice"]["bid"])


def calc_atr(candles, period=14):
    if len(candles) <= period:
        return 1.0
    trs = []
    for i in range(1, len(candles)):
        high = candles[i]["highPrice"]["bid"]
        low = candles[i]["lowPrice"]["bid"]
        prev_close = candles[i - 1]["closePrice"]["bid"]
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    return sum(trs[-period:]) / period


def get_support_resistance(candles, lookback=20):
    window = candles[-lookback - 1:-1] if len(candles) > lookback else candles[:-1]
    if not window:
        window = candles
    support = min(c["lowPrice"]["bid"] for c in window)
    resistance = max(c["highPrice"]["bid"] for c in window)
    return support, resistance


def open_position(auth_headers, epic, direction, size, stop_dist, profit_dist):
    url = f"{BASE_URL}/api/v1/positions"
    payload = {
        "epic": epic,
        "direction": direction,
        "size": size,
        "guaranteedStop": False,
        "stopDistance": round(stop_dist, 2),
        "profitDistance": round(profit_dist, 2),
    }
    resp = requests.post(url, json=payload, headers=auth_headers, timeout=15)
    if resp.status_code in (200, 201):
        print(f"[YENİ MÖVQE] {direction} {epic} | Size: {size} | SL: {stop_dist:.2f} | TP: {profit_dist:.2f}")
    else:
        print(f"[MÖVQE XƏTASI] ({resp.status_code}): {resp.text}")


def update_position_tracking(positions):
    global _last_sl_timestamp
    now = time.time()
    current_ids = set()

    with _state_lock:
        for item in positions:
            pos = item.get("position", {})
            deal_id = pos.get("dealId")
            if not deal_id:
                continue
            current_ids.add(deal_id)
            upl = float(pos.get("upl", 0.0))
            _tracked_positions[deal_id] = upl

        closed_ids = [did for did in _tracked_positions if did not in current_ids]
        for did in closed_ids:
            last_upl = _tracked_positions.pop(did, 0.0)
            if last_upl < 0:
                _last_sl_timestamp = now
                print(f"[COOLDOWN] Mövqe {did} mənfi UPL ({last_upl:.2f}) ilə bağlandı. {SL_COOLDOWN_SEC} san. fasilə.")


def run_once():
    print(f"\n[START] Rejim: {'LIVE' if LIVE_TRADING else 'DEMO'} | Hədəf: {EFFECTIVE_TARGET_USD:.2f} USD | TF: {CANDLE_RESOLUTION} | VWAP-FAST")
    if not (CAP_API_KEY and CAP_IDENTIFIER and CAP_PASSWORD):
        print("[XƏTA] API açarları (CAP_API_KEY / CAP_IDENTIFIER / CAP_PASSWORD) boşdur!")
        return

    auth_headers = create_session()
    positions = get_open_positions(auth_headers)
    update_position_tracking(positions)

    active_count = 0
    for item in positions:
        pos = item.get("position", {})
        mkt = item.get("market", {})
        epic = mkt.get("epic", "")
        deal_id = pos.get("dealId")
        direction = pos.get("direction")
        size = pos.get("size", TRADE_SIZE)
        upl = float(pos.get("upl", 0.0))

        if COUNT_ALL_POSITIONS or epic == GOLD_EPIC:
            active_count += 1

        print(f"[MÖVQE] {epic} | {direction} | DealID: {deal_id} | UPL: {upl:.2f} USD")

        if epic == GOLD_EPIC and upl >= EFFECTIVE_TARGET_USD:
            print(f"[HƏDƏF ÇATDI] UPL ({upl:.2f}) >= {EFFECTIVE_TARGET_USD:.2f} USD -> Bağlanır...")
            if close_position(auth_headers, deal_id, direction, size):
                active_count = max(0, active_count - 1)

    if active_count >= MAX_OPEN_POSITIONS:
        print(f"[GÖZLƏMƏ] Aktiv mövqe sayı ({active_count}) limitə çatıb ({MAX_OPEN_POSITIONS}).")
        return

    with _state_lock:
        elapsed_since_sl = time.time() - _last_sl_timestamp
        if _last_sl_timestamp > 0 and elapsed_since_sl < SL_COOLDOWN_SEC:
            rem = int(SL_COOLDOWN_SEC - elapsed_since_sl)
            print(f"[GÖZLƏMƏ] Stop sonrası fasilə davam edir ({rem} san. qalıb).")
            return

    candles = get_candles(auth_headers, GOLD_EPIC, CANDLE_RESOLUTION, count=100)
    if len(candles) < 25:
        print("[XƏTA] Kifayət qədər şam məlumatı gəlmədi.")
        return

    last_price = float(candles[-1]["closePrice"]["bid"])
    prev_open = float(candles[-2]["openPrice"]["bid"])
    prev_close = float(candles[-2]["closePrice"]["bid"])
    prev2_close = float(candles[-3]["closePrice"]["bid"])

    vwap = calc_vwap(candles[:-1], VWAP_LOOKBACK)
    atr = calc_atr(candles[:-1], 14)
    support, resistance = get_support_resistance(candles, SR_LOOKBACK)

    pullback_zone = atr * VWAP_PULLBACK_ATR
    sr_buffer = atr * SR_BUFFER_ATR
    dist_to_vwap = abs(last_price - vwap)

    stop_dist = max(atr * SL_ATR_MULT, MIN_STOP_LOSS)
    profit_dist = max(atr * TP_ATR_MULT, MIN_PROFIT_DIST)

    print(
        f"[ANALİZ] Qiymət: {last_price:.2f} | VWAP: {vwap:.2f} | dVWAP: {dist_to_vwap:.2f} "
        f"| Sup: {support:.2f} | Res: {resistance:.2f} | ATR: {atr:.2f}"
    )

    near_vwap = dist_to_vwap <= pullback_zone
    local_buy_bounce = prev_close > prev_open and last_price >= prev2_close
    local_sell_drop = prev_close < prev_open and last_price <= prev2_close

    if last_price > vwap and (near_vwap or local_buy_bounce):
        if (resistance - last_price) <= sr_buffer:
            print(f"[SİQNAL BLOKLANDI] Qiymət dirəncə ({resistance:.2f}) çox yaxındır, BUY açılmır.")
            return
        open_position(auth_headers, GOLD_EPIC, "BUY", TRADE_SIZE, stop_dist, profit_dist)

    elif last_price < vwap and (near_vwap or local_sell_drop):
        if (last_price - support) <= sr_buffer:
            print(f"[SİQNAL BLOKLANDI] Qiymət dəstəyə ({support:.2f}) çox yaxındır, SELL açılmır.")
            return
        open_position(auth_headers, GOLD_EPIC, "SELL", TRADE_SIZE, stop_dist, profit_dist)

    else:
        print("[SİQNAL YOXDUR] Tez giriş şərti hələ yaranmayıb.")


def bot_loop():
    while True:
        try:
            run_once()
        except Exception as e:
            print(f"[DÖVR XƏTASI] {e}")
        print(f"[GÖZLƏMƏ] Növbəti yoxlama {LOOP_INTERVAL_SEC} saniyə sonra...")
        time.sleep(LOOP_INTERVAL_SEC)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Capital Gold Bot is running.")

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    t = threading.Thread(target=bot_loop, daemon=True)
    t.start()

    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    print(f"[SERVER] HTTP dinləyici {port} portunda işə düşdü.")
    server.serve_forever()
