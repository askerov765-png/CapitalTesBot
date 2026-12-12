import os
import requests

BASE_URL = "https://api-capital.backend-capital.com"

API_KEY = os.getenv("CAP_API_KEY", "").strip()
IDENTIFIER = os.getenv("CAP_IDENTIFIER", "").strip()
PASSWORD = os.getenv("CAP_PASSWORD", "").strip()

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").lower() == "true"
MIN_TARGET_PROFIT_USD = 0.50
RAW_TARGET_PROFIT = float(os.getenv("TARGET_PROFIT_USD", "0.50"))
TARGET_PROFIT_USD = max(RAW_TARGET_PROFIT, MIN_TARGET_PROFIT_USD)

MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "1"))
EPIC = os.getenv("GOLD_EPIC", "GOLD").strip()
TRADE_SIZE = float(os.getenv("TRADE_SIZE", "0.01"))


def create_session():
    url = f"{BASE_URL}/api/v1/session"
    headers = {
        "X-CAP-API-KEY": API_KEY,
        "Content-Type": "application/json",
    }
    payload = {
        "identifier": IDENTIFIER,
        "password": PASSWORD,
        "encryptedPassword": False,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=20)
    resp.raise_for_status()
    cst = resp.headers.get("CST")
    sec_token = resp.headers.get("X-SECURITY-TOKEN")
    if not cst or not sec_token:
        raise RuntimeError("Avtorizasiya tokenləri alınmadı.")
    return {
        "X-CAP-API-KEY": API_KEY,
        "CST": cst,
        "X-SECURITY-TOKEN": sec_token,
        "Content-Type": "application/json",
    }


def get_market_info(headers, epic):
    url = f"{BASE_URL}/api/v1/markets/{epic}"
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    snapshot = data.get("snapshot", {})
    status = snapshot.get("marketStatus", "UNKNOWN")
    bid = snapshot.get("bid")
    offer = snapshot.get("offer")
    return status, bid, offer


def get_open_positions(headers):
    url = f"{BASE_URL}/api/v1/positions"
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    positions = data.get("positions", [])
    gold_positions = [
        p for p in positions
        if p.get("market", {}).get("epic") in (EPIC, "XAUUSD", "GOLD")
    ]
    return gold_positions


def close_position(headers, deal_id, upl):
    if not LIVE_TRADING:
        print(
            f"[DRY_RUN] Mövqe bağlanacaqdı: dealId={deal_id}, "
            f"UPL={upl:.2f} USD >= Hədəf={TARGET_PROFIT_USD:.2f} USD (LIVE_TRADING=False)."
        )
        return
    url = f"{BASE_URL}/api/v1/positions/{deal_id}"
    resp = requests.delete(url, headers=headers, timeout=20)
    resp.raise_for_status()
    print(f"[LIVE] Hədəf mənfəətdə mövqe bağlandı: dealId={deal_id}, UPL={upl:.2f} USD")


def get_candles(headers, epic, resolution="MINUTE_15", max_bars=100):
    url = f"{BASE_URL}/api/v1/prices/{epic}"
    params = {"resolution": resolution, "max": max_bars}
    resp = requests.get(url, headers=headers, params=params, timeout=20)
    resp.raise_for_status()
    prices = resp.json().get("prices", [])
    candles = []
    for bar in prices:
        high = float(bar["highPrice"]["bid"])
        low = float(bar["lowPrice"]["bid"])
        close = float(bar["closePrice"]["bid"])
        candles.append({"high": high, "low": low, "close": close})
    return candles


def calc_ema(values, period):
    k = 2 / (period + 1)
    ema = values[0]
    for price in values[1:]:
        ema = price * k + ema * (1 - k)
    return ema


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[-period - 1 + i] - closes[-period - 1 + i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def calc_atr(candles, period=14):
    if len(candles) < period + 1:
        return 0.0
    trs = []
    for i in range(-period, 0):
        high = candles[i]["high"]
        low = candles[i]["low"]
        prev_close = candles[i - 1]["close"]
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
    return sum(trs) / period


def open_position(headers, epic, direction, size, stop_distance, profit_distance, market_status):
    sl_rounded = round(stop_distance, 2)
    tp_rounded = round(profit_distance, 2)

    if market_status != "TRADEABLE":
        print(
            f"Bazar aktiv deyil (marketStatus={market_status}), "
            f"yeni {direction} mövqeyi açılmır."
        )
        return

    if not LIVE_TRADING:
        print(
            f"[DRY_RUN] Yeni {direction} əməliyyatı açılacaqdı: "
            f"epic={epic}, size={size}, SL_dist={sl_rounded:.2f}, TP_dist={tp_rounded:.2f}."
        )
        return

    url = f"{BASE_URL}/api/v1/positions"
    payload = {
        "epic": epic,
        "direction": direction,
        "size": size,
        "guaranteedStop": False,
        "stopDistance": sl_rounded,
        "profitDistance": tp_rounded,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=20)
    resp.raise_for_status()
    print(f"[LIVE] Yeni {direction} mövqeyi açıldı: {resp.json()}")


def main():
    if RAW_TARGET_PROFIT < MIN_TARGET_PROFIT_USD:
        print(
            f"Qeyd: TARGET_PROFIT_USD ({RAW_TARGET_PROFIT:.2f}) minimum həddən aşağıdır, "
            f"{TARGET_PROFIT_USD:.2f} USD olaraq tənzimləndi."
        )

    headers = create_session()
    market_status, live_bid, live_offer = get_market_info(headers, EPIC)
    gold_positions = get_open_positions(headers)

    bid_str = f"{float(live_bid):.2f}" if live_bid is not None else "N/A"
    offer_str = f"{float(live_offer):.2f}" if live_offer is not None else "N/A"

    print(
        f"LIVE_TRADING={LIVE_TRADING} | Bazar statusu: {market_status} | "
        f"Canlı Bid/Ask: {bid_str} / {offer_str} | "
        f"Açıq Qızıl mövqeləri: {len(gold_positions)}/{MAX_OPEN_POSITIONS} | "
        f"Hədəf profit: {TARGET_PROFIT_USD:.2f} USD"
    )

    for pos in gold_positions:
        pos_data = pos.get("position", {})
        deal_id = pos_data.get("dealId")
        direction = pos_data.get("direction", "?")
        size = pos_data.get("size", "?")
        upl = float(pos_data.get("upl", 0.0))
        print(
            f"Mövqe dealId={deal_id} ({direction}, size={size}) | "
            f"Cari UPL: {upl:.2f} USD / Hədəf: {TARGET_PROFIT_USD:.2f} USD"
        )
        if upl >= TARGET_PROFIT_USD:
            close_position(headers, deal_id, upl)

    if len(gold_positions) >= MAX_OPEN_POSITIONS:
        print("Maksimum açıq mövqe limitinə çatılıb, yeni giriş axtarılmır.")
        return

    candles = get_candles(headers, EPIC, resolution="MINUTE_15", max_bars=80)
    if len(candles) < 60:
        print("Kifayət qədər şam məlumatı alınmadı (bazar bağlı və ya məlumat az ola bilər).")
        return

    closes = [c["close"] for c in candles]
    last_price = closes[-1]
    ema20 = calc_ema(closes[-60:], 20)
    ema50 = calc_ema(closes[-60:], 50)
    rsi = calc_rsi(closes, 14)
    atr = calc_atr(candles, 14)

    print(
        f"Şam Qiyməti (Bid): {last_price:.2f} | EMA20: {ema20:.2f} | EMA50: {ema50:.2f} | "
        f"RSI: {rsi:.2f} | ATR: {atr:.2f}"
    )

    if atr <= 0:
        print("ATR sıfırdır, siqnal buraxılır.")
        return

    stop_distance = max(atr * 1.5, 1.0)
    profit_distance = max(atr * 2.0, 1.5)

    if ema20 > ema50 and 45 <= rsi <= 68:
        print("BUY siqnalı yarandı (EMA20 > EMA50 və RSI uyğundur).")
        open_position(headers, EPIC, "BUY", TRADE_SIZE, stop_distance, profit_distance, market_status)
    elif ema20 < ema50 and 32 <= rsi <= 55:
        print("SELL siqnalı yarandı (EMA20 < EMA50 və RSI uyğundur).")
        open_position(headers, EPIC, "SELL", TRADE_SIZE, stop_distance, profit_distance, market_status)
    else:
        print("Siqnal şərtləri ödənmədi, gözləmə rejimindədir.")


if __name__ == "__main__":
    main()
