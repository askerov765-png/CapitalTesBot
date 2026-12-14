import os
import sys
import requests

BASE_URL = "https://api-capital.backend-capital.com"

API_KEY = os.getenv("CAP_API_KEY", "").strip()
IDENTIFIER = os.getenv("CAP_IDENTIFIER", "").strip()
PASSWORD = os.getenv("CAP_PASSWORD", "").strip()

LIVE_TRADING = os.getenv("LIVE_TRADING", "false").strip().lower() == "true"
MIN_TARGET_PROFIT_USD = float(os.getenv("MIN_TARGET_PROFIT_USD", "0.10"))
RAW_TARGET_PROFIT = float(os.getenv("TARGET_PROFIT_USD", "0.15"))
TARGET_PROFIT_USD = max(RAW_TARGET_PROFIT, MIN_TARGET_PROFIT_USD)

SL_ATR_MULT = float(os.getenv("SL_ATR_MULT", "1.5"))
MIN_STOP_LOSS = float(os.getenv("MIN_STOP_LOSS", "1.0"))
TP_ATR_MULT = float(os.getenv("TP_ATR_MULT", "2.0"))
MIN_PROFIT_DIST = float(os.getenv("MIN_PROFIT_DIST", "1.5"))

MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "1"))
COUNT_ALL_POSITIONS = os.getenv("COUNT_ALL_POSITIONS", "true").strip().lower() == "true"
EPIC = os.getenv("GOLD_EPIC", "GOLD").strip()
TRADE_SIZE = float(os.getenv("TRADE_SIZE", "0.01"))
CANDLE_RESOLUTION = os.getenv("CANDLE_RESOLUTION", "MINUTE_5").strip()


def validate_config():
    missing = []
    if not API_KEY:
        missing.append("CAP_API_KEY")
    if not IDENTIFIER:
        missing.append("CAP_IDENTIFIER")
    if not PASSWORD:
        missing.append("CAP_PASSWORD")

    if missing:
        raise ValueError(
            f"Çatışmayan və ya boş env dəyişənləri: {', '.join(missing)}. "
            "GitHub Secrets bölməsini yoxla."
        )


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
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Sessiya yaradıla bilmədi (HTTP {resp.status_code}): {resp.text}"
        )

    cst = resp.headers.get("CST")
    sec_token = resp.headers.get("X-SECURITY-TOKEN")
    if not cst or not sec_token:
        raise RuntimeError("Cavab başlığında CST və ya X-SECURITY-TOKEN tapılmadı.")

    return {
        "X-CAP-API-KEY": API_KEY,
        "CST": cst,
        "X-SECURITY-TOKEN": sec_token,
        "Content-Type": "application/json",
    }


def get_market_info(headers, epic):
    url = f"{BASE_URL}/api/v1/markets/{epic}"
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Bazar məlumatı alınmadı (epic={epic}, HTTP {resp.status_code}): {resp.text}"
        )
    data = resp.json()
    snapshot = data.get("snapshot", {})
    status = snapshot.get("marketStatus", "UNKNOWN")
    bid = snapshot.get("bid")
    offer = snapshot.get("offer")
    return status, bid, offer


def get_open_positions(headers):
    url = f"{BASE_URL}/api/v1/positions"
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Açıq mövqelər alınmadı (HTTP {resp.status_code}): {resp.text}"
        )
    data = resp.json()
    positions = data.get("positions", [])

    if COUNT_ALL_POSITIONS:
        return positions

    matched = []
    gold_tokens = {EPIC.upper(), "XAUUSD", "GOLD", "XAU"}
    for p in positions:
        market = p.get("market", {})
        pos_epic = str(market.get("epic", "")).upper()
        inst_name = str(market.get("instrumentName", "")).upper()
        if (
            pos_epic in gold_tokens
            or "GOLD" in pos_epic
            or "GOLD" in inst_name
            or "XAU" in pos_epic
        ):
            matched.append(p)
    return matched


def close_position(headers, deal_id, upl):
    if not LIVE_TRADING:
        print(
            f"[SƏBƏB: LIVE_TRADING=false] Mövqe bağlanmadı: dealId={deal_id}, "
            f"UPL={upl:.2f} USD >= Hədəf={TARGET_PROFIT_USD:.2f} USD."
        )
        return False

    if not deal_id:
        print(f"[XƏTA: BAĞLANMA] dealId boşdur, mövqe bağlana bilmədi (UPL={upl:.2f} USD).")
        return False

    del_url = f"{BASE_URL}/api/v1/positions/{deal_id}"
    resp = requests.delete(del_url, headers=headers, timeout=20)
    if resp.status_code < 400:
        print(f"[LIVE] Hədəf mənfəətdə mövqe bağlandı: dealId={deal_id}, UPL={upl:.2f} USD")
        return True

    print(
        f"[QEYD: BAĞLANMA] DELETE alınmadı (dealId={deal_id}, HTTP {resp.status_code}): "
        f"{resp.text} — OTC bağlama cəhd edilir..."
    )
    otc_url = f"{BASE_URL}/api/v1/positions/otc/close"
    otc_payload = {"dealId": deal_id}
    otc_resp = requests.post(otc_url, json=otc_payload, headers=headers, timeout=20)
    if otc_resp.status_code < 400:
        print(
            f"[LIVE] Mövqe OTC ilə bağlandı: dealId={deal_id}, "
            f"UPL={upl:.2f} USD | cavab={otc_resp.text}"
        )
        return True

    print(
        f"[XƏTA: BAĞLANMA] Mövqe bağlana bilmədi (dealId={deal_id}, "
        f"DELETE={resp.status_code}, OTC={otc_resp.status_code}): {otc_resp.text}"
    )
    return False


def get_candles(headers, epic, resolution="MINUTE_5", max_bars=100):
    url = f"{BASE_URL}/api/v1/prices/{epic}"
    params = {"resolution": resolution, "max": max_bars}
    resp = requests.get(url, headers=headers, params=params, timeout=20)
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Şam məlumatı alınmadı (epic={epic}, res={resolution}, "
            f"HTTP {resp.status_code}): {resp.text}"
        )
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


def calc_ema_series(values, period):
    if not values:
        return []
    k = 2 / (period + 1)
    series = [values[0]]
    for price in values[1:]:
        series.append(price * k + series[-1] * (1 - k))
    return series


def calc_macd(closes, fast_period=12, slow_period=26, signal_period=9):
    if len(closes) < slow_period + signal_period:
        return 0.0, 0.0, 0.0

    ema_fast = calc_ema_series(closes, fast_period)
    ema_slow = calc_ema_series(closes, slow_period)
    macd_series = [f - s for f, s in zip(ema_fast, ema_slow)]
    signal_series = calc_ema_series(macd_series, signal_period)

    macd_val = macd_series[-1]
    signal_val = signal_series[-1]
    hist_val = macd_val - signal_val
    return macd_val, signal_val, hist_val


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


def open_position(
    headers, epic, direction, size, stop_distance, profit_distance, market_status
):
    sl_rounded = round(max(stop_distance, MIN_STOP_LOSS), 2)
    tp_rounded = round(max(profit_distance, MIN_PROFIT_DIST), 2)

    if market_status != "TRADEABLE":
        print(
            f"[SƏBƏB: BAZAR AKTİV DEYİL] marketStatus={market_status}. "
            f"Yeni {direction} əməliyyatı açılmadı."
        )
        return

    if not LIVE_TRADING:
        print(
            f"[SƏBƏB: LIVE_TRADING=false] Real əməliyyat göndərilmədi (simulyasiya): "
            f"direction={direction}, epic={epic}, size={size}, "
            f"SL_dist={sl_rounded:.2f}, TP_dist={tp_rounded:.2f}."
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
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Order açılmadı ({direction}, HTTP {resp.status_code}): {resp.text}"
        )
    print(
        f"[LIVE] Yeni {direction} mövqeyi açıldı (SL_dist={sl_rounded:.2f}, "
        f"TP_dist={tp_rounded:.2f}): {resp.json()}"
    )


def main():
    validate_config()

    if RAW_TARGET_PROFIT < MIN_TARGET_PROFIT_USD:
        print(
            f"[LOG] TARGET_PROFIT_USD ({RAW_TARGET_PROFIT:.2f}) minimum həddən aşağıdır, "
            f"{TARGET_PROFIT_USD:.2f} USD edildi."
        )

    headers = create_session()
    market_status, live_bid, live_offer = get_market_info(headers, EPIC)
    open_positions = get_open_positions(headers)

    bid_str = f"{float(live_bid):.2f}" if live_bid is not None else "N/A"
    offer_str = f"{float(live_offer):.2f}" if live_offer is not None else "N/A"

    print(
        f"[START] LIVE_TRADING={LIVE_TRADING} | EPIC={EPIC} | Res={CANDLE_RESOLUTION} | "
        f"Status={market_status} | Bid/Ask={bid_str}/{offer_str} | "
        f"Açıq mövqe={len(open_positions)}/{MAX_OPEN_POSITIONS} | "
        f"Hədəf={TARGET_PROFIT_USD:.2f} USD | SL_mult={SL_ATR_MULT}"
    )

    if not LIVE_TRADING:
        print("[QEYD] LIVE_TRADING false olduğu üçün bot yalnız analiz və simulyasiya edir.")

    closed_count = 0
    for pos in open_positions:
        pos_data = pos.get("position", {})
        market_data = pos.get("market", {})
        pos_epic = market_data.get("epic", "?")
        deal_id = pos_data.get("dealId")
        direction = pos_data.get("direction", "?")
        size = pos_data.get("size", "?")
        upl = float(pos_data.get("upl", 0.0))
        print(
            f"[MÖVQE] epic={pos_epic} | dealId={deal_id} ({direction}, size={size}) | "
            f"UPL={upl:.2f} USD / Hədəf={TARGET_PROFIT_USD:.2f} USD"
        )
        if upl >= TARGET_PROFIT_USD:
            if close_position(headers, deal_id, upl):
                closed_count += 1

    active_positions_count = max(len(open_positions) - closed_count, 0)
    if closed_count > 0:
        print(
            f"[LOG] {closed_count} mövqe bağlandı. Qalan təxmini açıq mövqe: "
            f"{active_positions_count}/{MAX_OPEN_POSITIONS}"
        )

    if active_positions_count >= MAX_OPEN_POSITIONS:
        print(
            f"[SƏBƏB: LİMİT DOLUDUR] Açıq mövqe sayı ({active_positions_count}) "
            f"MAX_OPEN_POSITIONS ({MAX_OPEN_POSITIONS}) həddinə çatıb."
        )
        return

    candles = get_candles(headers, EPIC, resolution=CANDLE_RESOLUTION, max_bars=80)
    if len(candles) < 60:
        print(
            f"[SƏBƏB: ŞAM AZDIR] Yalnız {len(candles)} şam gəldi (minimum 60 lazımdır). "
            "Bazar bağlı və ya epic adı fərqli ola bilər."
        )
        return

    closes = [c["close"] for c in candles]
    last_price = closes[-1]
    ema20 = calc_ema(closes[-60:], 20)
    ema50 = calc_ema(closes[-60:], 50)
    macd_val, signal_val, hist_val = calc_macd(closes)
    rsi = calc_rsi(closes, 14)
    atr = calc_atr(candles, 14)

    print(
        f"[ANALİZ] Close={last_price:.2f} | EMA20={ema20:.2f} | EMA50={ema50:.2f} | "
        f"MACD={macd_val:.4f} (Sig={signal_val:.4f}, Hist={hist_val:.4f}) | "
        f"RSI={rsi:.2f} | ATR={atr:.2f}"
    )

    if atr <= 0:
        print("[SƏBƏB: ATR=0] Volatillik sıfır göründü, siqnal verilmir.")
        return

    stop_distance = max(atr * SL_ATR_MULT, MIN_STOP_LOSS)
    profit_distance = max(atr * TP_ATR_MULT, MIN_PROFIT_DIST)

    ema_bull = ema20 > ema50
    ema_bear = ema20 < ema50
    macd_bull = macd_val > signal_val
    macd_bear = macd_val < signal_val

    if ema_bull and macd_bull:
        print(
            f"[SİQNAL: BUY] EMA20 > EMA50 və MACD > Signal "
            f"(SL_dist={stop_distance:.2f}, TP_dist={profit_distance:.2f})."
        )
        open_position(
            headers,
            EPIC,
            "BUY",
            TRADE_SIZE,
            stop_distance,
            profit_distance,
            market_status,
        )
    elif ema_bear and macd_bear:
        print(
            f"[SİQNAL: SELL] EMA20 < EMA50 və MACD < Signal "
            f"(SL_dist={stop_distance:.2f}, TP_dist={profit_distance:.2f})."
        )
        open_position(
            headers,
            EPIC,
            "SELL",
            TRADE_SIZE,
            stop_distance,
            profit_distance,
            market_status,
        )
    else:
        reasons = []
        if not ema_bull and not ema_bear:
            reasons.append("EMA20 və EMA50 bərabərdir")
        elif ema_bull and not macd_bull:
            reasons.append("BUY üçün EMA20>EMA50 var, amma MACD <= Signal")
        elif ema_bear and not macd_bear:
            reasons.append("SELL üçün EMA20<EMA50 var, amma MACD >= Signal")
        print(f"[SƏBƏB: SİQNAL YOXDUR] {' | '.join(reasons)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[XƏTA] Bot dayandı: {exc}")
        sys.exit(1)
