import os
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import pandas as pd
import numpy as np


def get_env_any(names, default=""):
    for name in names:
        val = os.getenv(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return default


# --- AYARLAR (Environment Variables) ---
API_KEY = get_env_any(["CAPITAL_API_KEY", "API_KEY", "CAP_API_KEY"])
IDENTIFIER = get_env_any([
    "CAPITAL_IDENTIFIER",
    "IDENTIFIER",
    "CAP_IDENTIFIER",
    "CAPITAL_EMAIL",
    "EMAIL",
])
API_PASSWORD = get_env_any([
    "CAPITAL_PASSWORD",
    "API_PASSWORD",
    "CAP_PASSWORD",
    "PASSWORD",
])
IS_DEMO = get_env_any(["CAPITAL_DEMO", "IS_DEMO", "DEMO"], "false").lower() == "true"

EPIC = get_env_any(["CAPITAL_EPIC", "EPIC"], "GOLD")
RESOLUTION = get_env_any(["CANDLE_RESOLUTION", "RESOLUTION", "TF"], "MINUTE_2")
TARGET_PROFIT_USD = float(get_env_any(["TARGET_PROFIT_USD"], "0.15"))
ORDER_SIZE = float(get_env_any(["ORDER_SIZE"], "0.02"))
MIN_BALANCE_USD = float(get_env_any(["MIN_BALANCE_USD"], "0.50"))
ADX_MIN = float(get_env_any(["ADX_MIN"], "18.0"))
LOOP_INTERVAL_SEC = int(get_env_any(["LOOP_INTERVAL_SEC"], "20"))
PORT = int(get_env_any(["PORT"], "10000"))
DRY_RUN = get_env_any(["DRY_RUN"], "false").lower() == "true"

BASE_URL = (
    "https://demo-api-capital.backend-capital.com/api/v1"
    if IS_DEMO
    else "https://api-capital.backend-capital.com/api/v1"
)


# --- RENDER HEALTH SERVER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    print(f"[SERVER] HTTP dinləyici {PORT} portunda işə düşdü.", flush=True)
    server.serve_forever()


# --- İNDİKATORLAR ---
def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()

    out = df.copy()
    for col in ["open", "high", "low", "close"]:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out = out.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if len(out) < 20:
        return pd.DataFrame()

    out["ema20"] = out["close"].ewm(span=20, adjust=False).mean()
    out["ema50"] = out["close"].ewm(span=50, adjust=False).mean()

    prev_close = out["close"].shift(1)
    tr = pd.concat(
        [
            out["high"] - out["low"],
            (out["high"] - prev_close).abs(),
            (out["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr"] = tr.rolling(14).mean()

    up_move = out["high"] - out["high"].shift(1)
    down_move = out["low"].shift(1) - out["low"]

    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    atr14 = tr.rolling(14).mean().replace(0, np.nan)
    plus_di = 100.0 * pd.Series(plus_dm, index=out.index).rolling(14).mean() / atr14
    minus_di = 100.0 * pd.Series(minus_dm, index=out.index).rolling(14).mean() / atr14

    dx = ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)) * 100.0
    out["adx"] = dx.rolling(14).mean()

    out = out.dropna(subset=["ema20", "ema50", "atr", "adx"]).reset_index(drop=True)
    return out


# --- AKTİV SİQNAL MƏNTİQİ ---
def check_active_signal(df: pd.DataFrame, adx_min: float = 18.0):
    if len(df) < 3:
        return None

    prev = df.iloc[-2]
    curr = df.iloc[-1]

    if float(curr["adx"]) < adx_min:
        return None

    bullish_candle = curr["close"] > curr["open"] and curr["close"] > prev["close"]
    above_emas = curr["close"] > curr["ema20"] and curr["ema20"] >= curr["ema50"]
    breakout_up = prev["close"] <= prev["ema20"] and curr["close"] > curr["ema20"]

    if bullish_candle and (above_emas or breakout_up):
        return "BUY"

    bearish_candle = curr["close"] < curr["open"] and curr["close"] < prev["close"]
    below_emas = curr["close"] < curr["ema20"] and curr["ema20"] <= curr["ema50"]
    breakout_down = prev["close"] >= prev["ema20"] and curr["close"] < curr["ema20"]

    if bearish_candle and (below_emas or breakout_down):
        return "SELL"

    return None


# --- CAPITAL.COM API ---
class CapitalClient:
    def __init__(self):
        self.session = requests.Session()
        self.cst = None
        self.x_security_token = None

    def create_session(self):
        if not API_KEY or not IDENTIFIER or not API_PASSWORD:
            missing = []
            if not API_KEY:
                missing.append("CAPITAL_API_KEY")
            if not IDENTIFIER:
                missing.append("CAPITAL_IDENTIFIER")
            if not API_PASSWORD:
                missing.append("CAPITAL_PASSWORD")
            raise RuntimeError(f"Çatışmayan env dəyişənləri: {', '.join(missing)}")

        url = f"{BASE_URL}/session"
        headers = {
            "X-CAP-API-KEY": API_KEY,
            "Content-Type": "application/json",
        }
        payload = {
            "identifier": IDENTIFIER,
            "password": API_PASSWORD,
        }
        resp = self.session.post(url, json=payload, headers=headers, timeout=15)
        if not resp.ok:
            raise RuntimeError(f"Session {resp.status_code}: {resp.text}")
        self.cst = resp.headers.get("CST")
        self.x_security_token = resp.headers.get("X-SECURITY-TOKEN")

    def _auth_headers(self):
        if not self.cst or not self.x_security_token:
            self.create_session()
        return {
            "X-CAP-API-KEY": API_KEY,
            "CST": self.cst,
            "X-SECURITY-TOKEN": self.x_security_token,
            "Content-Type": "application/json",
        }

    def get_account_balance(self):
        url = f"{BASE_URL}/accounts"
        resp = self.session.get(url, headers=self._auth_headers(), timeout=15)
        if resp.status_code in (401, 403):
            self.create_session()
            resp = self.session.get(url, headers=self._auth_headers(), timeout=15)
        resp.raise_for_status()
        accounts = resp.json().get("accounts", [])
        if not accounts:
            return 0.0, "USD"
        acc = accounts[0]
        bal = float(acc.get("balance", {}).get("available", 0.0))
        curr = acc.get("currency", "USD")
        return bal, curr

    def has_open_position(self, epic: str) -> bool:
        url = f"{BASE_URL}/positions"
        resp = self.session.get(url, headers=self._auth_headers(), timeout=15)
        if resp.status_code in (401, 403):
            self.create_session()
            resp = self.session.get(url, headers=self._auth_headers(), timeout=15)
        resp.raise_for_status()
        positions = resp.json().get("positions", [])
        for item in positions:
            market_epic = item.get("market", {}).get("epic", "")
            if market_epic == epic:
                return True
        return False

    def get_candles(self, epic: str, resolution: str, max_points: int = 200) -> pd.DataFrame:
        url = f"{BASE_URL}/prices/{epic}"
        params = {"resolution": resolution, "max": max_points}
        resp = self.session.get(url, headers=self._auth_headers(), params=params, timeout=15)
        if resp.status_code in (401, 403):
            self.create_session()
            resp = self.session.get(url, headers=self._auth_headers(), params=params, timeout=15)
        resp.raise_for_status()

        prices = resp.json().get("prices", [])
        rows = []
        for p in prices:
            dt = p.get("snapshotTimeUTC") or p.get("snapshotTime")
            o_bid = p.get("openPrice", {}).get("bid")
            h_bid = p.get("highPrice", {}).get("bid")
            l_bid = p.get("lowPrice", {}).get("bid")
            c_bid = p.get("closePrice", {}).get("bid")
            if None not in (dt, o_bid, h_bid, l_bid, c_bid):
                rows.append({
                    "time": str(dt).replace(" ", "T"),
                    "open": float(o_bid),
                    "high": float(h_bid),
                    "low": float(l_bid),
                    "close": float(c_bid),
                })
        return pd.DataFrame(rows)

    def open_position(self, epic: str, direction: str, size: float, sl_dist: float, tp_dist: float):
        if DRY_RUN:
            print(
                f"[DRY_RUN] {direction} siqnalı tutuldu | Size: {size} | SL dist: {sl_dist:.2f} | TP dist: {tp_dist:.2f}",
                flush=True,
            )
            return

        url = f"{BASE_URL}/positions"
        payload = {
            "epic": epic,
            "direction": direction,
            "size": size,
            "guaranteedStop": False,
            "stopDistance": round(max(sl_dist, 0.5), 2),
            "profitDistance": round(max(tp_dist, 0.5), 2),
        }
        resp = self.session.post(url, headers=self._auth_headers(), json=payload, timeout=15)
        if not resp.ok:
            raise RuntimeError(f"Order {resp.status_code}: {resp.text}")
        print(f"[ORDER] Əməliyyat açıldı: {direction} {size} {epic} (SL: {payload['stopDistance']}, TP: {payload['profitDistance']})", flush=True)


# --- ƏSAS DÖVR ---
def main():
    threading.Thread(target=start_health_server, daemon=True).start()

    mode_label = "DRY-RUN" if DRY_RUN else "LIVE"
    print(
        f"[START] Rejim: {mode_label} | Hədəf: {TARGET_PROFIT_USD:.2f} USD | Size: {ORDER_SIZE:.2f} | TF: {RESOLUTION} | MinBal: {MIN_BALANCE_USD:.2f}",
        flush=True,
    )

    client = CapitalClient()
    checked_candles = set()

    while True:
        try:
            balance, currency = client.get_account_balance()
            print(f"[BALANS] {balance:.2f} {currency} (Min limit: {MIN_BALANCE_USD:.2f})", flush=True)

            if balance <= MIN_BALANCE_USD:
                print(
                    f"[STOP/LIMIT] Balans ({balance:.2f} {currency}) minimum limitdən ({MIN_BALANCE_USD:.2f}) aşağı və ya bərabərdir. Gözlənilir...",
                    flush=True,
                )
                time.sleep(LOOP_INTERVAL_SEC)
                continue

            if client.has_open_position(EPIC):
                print(f"[POZİSİYA] {EPIC} üzrə artıq açıq əməliyyat var. Bağlanması gözlənilir...", flush=True)
                time.sleep(LOOP_INTERVAL_SEC)
                continue

            raw_df = client.get_candles(EPIC, RESOLUTION, max_points=200)
            df = compute_indicators(raw_df)

            if len(df) >= 3:
                last_row = df.iloc[-1]
                candle_time = str(last_row["time"])
                close_val = float(last_row["close"])
                ema20_val = float(last_row["ema20"])
                ema50_val = float(last_row["ema50"])
                adx_val = float(last_row["adx"])
                atr_val = float(last_row["atr"])

                print(
                    f"[ANALİZ] Şam: {candle_time} | Close: {close_val:.2f} | EMA20: {ema20_val:.2f} | EMA50: {ema50_val:.2f} | ADX: {adx_val:.2f} | ATR: {atr_val:.2f}",
                    flush=True,
                )

                if candle_time not in checked_candles:
                    checked_candles.add(candle_time)
                    if len(checked_candles) > 500:
                        checked_candles = set(list(checked_candles)[-200:])

                    signal = check_active_signal(df, adx_min=ADX_MIN)
                    if signal in ("BUY", "SELL"):
                        sl_dist = max(atr_val * 0.7, 0.5)
                        tp_dist = max(atr_val * 1.1, 0.8)
                        client.open_position(EPIC, signal, ORDER_SIZE, sl_dist, tp_dist)
                    else:
                        print(
                            f"[SİQNAL YOXDUR] Qiymət istiqaməti EMA20/EMA50 və ya ADX>={int(ADX_MIN)} ilə tam üst-üstə düşmür.",
                            flush=True,
                        )
            else:
                print("[ANALİZ] İndikatorlar üçün kifayət qədər şam toplanmayıb.", flush=True)

        except Exception as exc:
            print(f"[XƏTA] {exc}", flush=True)

        print(f"[GÖZLƏMƏ] Növbəti yoxlama {LOOP_INTERVAL_SEC} saniyə sonra...", flush=True)
        time.sleep(LOOP_INTERVAL_SEC)


if __name__ == "__main__":
    main()
