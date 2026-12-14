import os
import time
from datetime import datetime, timezone, timedelta
import requests
import json

BOT_TOKEN = "9278123865:AAFuqm5j5y28tgM_llP_iRRva9ETMJnJgkI".strip()
CHAT_ID = "-1004358223369".strip()

COINS = {
    "EVAA protocol": "EVA (EVAAUSDT)",
    "bitcoin": "Bitcoin (BTCUSDT)",
    #"momentum": "Momentum (MMTUSDT)",
}

BINANCE_SYMBOLS = {
    "EVAA protocol": "EVAAUSDT",
    "bitcoin": "BTCUSDT",
    #"momentum": "MMTUSDT",
}

MARKET_BENCHMARK_SYMBOL = "BTCUSDT"
KLINE_INTERVAL = "5m"
KLINE_LIMIT = 60

POLL_INTERVAL_SECONDS = 300
RETRY_DELAY_SECONDS = 30

VS_CURRENCIES = ["usd", "egp"]
EGYPT_TZ = timezone(timedelta(hours=2))


def now_egypt_str() -> str:
    return datetime.now(EGYPT_TZ).strftime("%Y-%m-%d | %I:%M:%S %p")


def fetch_prices(coin_ids: list[str], vs_currencies: list[str]) -> dict:
    url = "https://api.coingecko.com/api/v3/simple/price"
    headers = {"User-Agent": "Mozilla/5.0"}
    ids_to_query = list(dict.fromkeys(coin_ids + (["ace"] if "fusionist" in coin_ids else [])))
    params = {
        "ids": ",".join(ids_to_query),
        "vs_currencies": ",".join(vs_currencies),
        "include_24hr_change": "true",
    }
    try:
        response = requests.get(url, params=params, headers=headers, timeout=20)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            if "fusionist" not in data and "ace" in data:
                data["fusionist"] = data["ace"]
            return data
    except Exception:
        pass
    return {}


def fetch_binance_klines(symbol: str, interval: str = "5m", limit: int = 60) -> list[dict]:
    url = "https://api.binance.com/api/v3/klines"
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    response = requests.get(url, params=params, timeout=20)
    response.raise_for_status()
    return [{"high": float(k[2]), "low": float(k[3]), "close": float(k[4])} for k in response.json()]


def fetch_bybit_klines(symbol: str, interval: str = "5m", limit: int = 60) -> list[dict]:
    interval_map = {"1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}
    url = "https://api.bybit.com/v5/market/kline"
    params = {"category": "spot", "symbol": symbol, "interval": interval_map.get(interval, "5"), "limit": limit}
    response = requests.get(url, params=params, timeout=20)
    response.raise_for_status()
    rows = list(reversed(response.json().get("result", {}).get("list", [])))
    return [{"high": float(r[2]), "low": float(r[3]), "close": float(r[4])} for r in rows]


def fetch_okx_klines(symbol: str, interval: str = "5m", limit: int = 60) -> list[dict]:
    bar_map = {"1m": "1m", "3m": "3m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D"}
    inst_id = f"{symbol[:-4]}-{symbol[-4:]}" if symbol.endswith("USDT") else symbol
    url = "https://www.okx.com/api/v5/market/candles"
    params = {"instId": inst_id, "bar": bar_map.get(interval, "5m"), "limit": str(limit)}
    response = requests.get(url, params=params, timeout=20)
    response.raise_for_status()
    rows = list(reversed(response.json().get("data", [])))
    return [{"high": float(r[2]), "low": float(r[3]), "close": float(r[4])} for r in rows]


def fetch_klines_with_fallback(symbol: str, interval: str = "5m", limit: int = 60) -> list[dict]:
    errors: list[str] = []
    for name, fetcher in (("Binance", fetch_binance_klines), ("Bybit", fetch_bybit_klines), ("OKX", fetch_okx_klines)):
        try:
            candles = fetcher(symbol, interval, limit)
            if candles:
                return candles
            errors.append(f"{name}: empty")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    raise RuntimeError(" | ".join(errors))


def _wilder_smooth(values: list[float], period: int) -> list[float]:
    smoothed: list[float] = [sum(values[:period])]
    for val in values[period:]:
        prev = smoothed[-1]
        smoothed.append(prev - (prev / period) + val)
    return smoothed


def compute_linear_regression_slope_pct(closes: list[float], lookback: int = 20) -> float:
    window = closes[-lookback:]
    n = len(window)
    mean_x = (n - 1) / 2.0
    mean_y = sum(window) / n
    if mean_y == 0:
        return 0.0
    numerator = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(window))
    denominator = sum((i - mean_x) ** 2 for i in range(n))
    slope_per_bar = numerator / denominator if denominator else 0.0
    return (slope_per_bar / mean_y) * 100.0


def compute_adx_di(candles: list[dict], period: int = 14, adx_threshold: float = 22.0) -> tuple[str, float]:
    if not candles or len(candles) < period + 2:
        return "SIDEWAYS", 0.0

    tr_list, plus_dm_list, minus_dm_list = [], [], []
    for i in range(1, len(candles)):
        curr, prev = candles[i], candles[i - 1]
        tr = max(curr["high"] - curr["low"], abs(curr["high"] - prev["close"]), abs(curr["low"] - prev["close"]))
        up_move = curr["high"] - prev["high"]
        down_move = prev["low"] - curr["low"]
        plus_dm_list.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm_list.append(down_move if (down_move > up_move and down_move > 0) else 0.0)

        tr_list.append(tr)

    smooth_tr = _wilder_smooth(tr_list, period)
    smooth_plus_dm = _wilder_smooth(plus_dm_list, period)
    smooth_minus_dm = _wilder_smooth(minus_dm_list, period)

    dx_list = []
    plus_di = minus_di = 0.0
    for tr_s, pdm_s, mdm_s in zip(smooth_tr, smooth_plus_dm, smooth_minus_dm):
        plus_di = 100.0 * (pdm_s / tr_s) if tr_s else 0.0
        minus_di = 100.0 * (mdm_s / tr_s) if tr_s else 0.0
        di_sum = plus_di + minus_di
        dx_list.append(100.0 * (abs(plus_di - minus_di) / di_sum) if di_sum else 0.0)

    adx_series = [sum(dx_list[:period]) / period]
    for dx in dx_list[period:]:
        adx_series.append(((adx_series[-1] * (period - 1)) + dx) / period)

    adx_val = adx_series[-1]
    if adx_val < adx_threshold:
        return "SIDEWAYS", adx_val
    if plus_di > minus_di:
        return "BULLISH", adx_val
    if minus_di > plus_di:
        return "BEARISH", adx_val
    return "SIDEWAYS", adx_val


def analyze_trend(market_candles: list[dict] | None, coin_candles: list[dict] | None, slope_threshold_pct: float = 0.04) -> dict:
    market_trend, market_slope = "SIDEWAYS", 0.0
    if market_candles and len(market_candles) >= 20:
        market_slope = compute_linear_regression_slope_pct([c["close"] for c in market_candles], lookback=20)
        if market_slope > slope_threshold_pct:
            market_trend = "BULLISH"
        elif market_slope < -slope_threshold_pct:
            market_trend = "BEARISH"

    coin_trend, coin_adx = "SIDEWAYS", 0.0
    if coin_candles:
        coin_trend, coin_adx = compute_adx_di(coin_candles, period=14, adx_threshold=22.0)

    if market_trend == "BULLISH" and coin_trend == "BULLISH":
        icon, label = "🟢", "صعود متوافق (السوق والعملة صاعدان)"
    elif market_trend == "BEARISH" and coin_trend == "BEARISH":
        icon, label = "🔴", "هبوط متوافق (السوق والعملة هابطان)"
    elif coin_trend == "BULLISH" and market_trend != "BULLISH":
        icon, label = "🟡", "العملة صاعدة لكن السوق غير صاعد (تباين/حذر)"
    elif coin_trend == "BEARISH" and market_trend != "BEARISH":
        icon, label = "🟠", "العملة هابطة لكن السوق غير هابط (ضعف خاص بالعملة)"
    else:
        icon, label = "⚪", "اتجاه عرضي / متذبذب (بدون اتجاه قوي)"

    return {
        "icon": icon,
        "label": label,
        "market_trend": market_trend,
        "market_slope": market_slope,
        "coin_trend": coin_trend,
        "coin_adx": coin_adx,
    }

def format_coin_block(label: str, coin_data: dict | None, trend_info: dict, coin_id: str = "") -> str:
    usd_val = coin_data.get("usd") if isinstance(coin_data, dict) else None

    if usd_val is None and isinstance(trend_info, dict):
        candles = trend_info.get("candles")
        if isinstance(candles, list) and len(candles) > 0:
            last_close = candles[-1].get("close")
            if last_close is not None:
                usd_val = float(last_close)

    if usd_val is None and coin_id:
        symbol = BINANCE_SYMBOLS.get(coin_id, "")
        pair_dash = f"{symbol[:-4]}_{symbol[-4:]}" if symbol.endswith("USDT") else ""
        pair_hyphen = f"{symbol[:-4]}-{symbol[-4:]}" if symbol.endswith("USDT") else ""

        # 1. Gate.io spot ticker
        if usd_val is None and pair_dash:
            try:
                r = requests.get(
                    "https://api.gateio.ws/api/v4/spot/tickers",
                    params={"currency_pair": pair_dash},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10,
                )
                r.raise_for_status()
                d = r.json()
                if isinstance(d, list) and d and d[0].get("last") is not None:
                    usd_val = float(d[0]["last"])
            except Exception:
                pass

        # 2. KuCoin spot ticker
        if usd_val is None and pair_hyphen:
            try:
                r = requests.get(
                    "https://api.kucoin.com/api/v1/market/orderbook/level1",
                    params={"symbol": pair_hyphen},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10,
                )
                r.raise_for_status()
                d = r.json()
                price = (d.get("data") or {}).get("price") if isinstance(d, dict) else None
                if price is not None:
                    usd_val = float(price)
            except Exception:
                pass

        # 3. CoinGecko simple price fallback
        if usd_val is None:
            try:
                r = requests.get(
                    "https://api.coingecko.com/api/v3/simple/price",
                    params={"ids": coin_id, "vs_currencies": "usd"},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10,
                )
                r.raise_for_status()
                d = r.json()
                price = (d.get(coin_id) or {}).get("usd") if isinstance(d, dict) else None
                if price is not None:
                    usd_val = float(price)
            except Exception:
                pass

    if usd_val is None:
        return f"• {label}:\n    السعر غير متوفر حالياً."

    usd = float(usd_val)
    egp = coin_data.get("egp") if isinstance(coin_data, dict) else None
    change_24h = coin_data.get("usd_24h_change") if isinstance(coin_data, dict) else None

    decimals = 4 if usd < 10 else 2
    usd_text = f"${usd:,.{decimals}f}"
    egp_text = f"E£{float(egp):,.2f}" if egp is not None else "غير متوفر"
    pct_text = f"{change_24h:+.2f}%" if change_24h is not None else "غير متوفر"

    market_ar = {"BULLISH": "↗ صاعد", "BEARISH": "↘ هابط", "SIDEWAYS": "↔ عرضي"}.get(trend_info.get("market_trend", "SIDEWAYS"), "↔ عرضي")
    coin_ar = {"BULLISH": "↗ صاعد", "BEARISH": "↘ هابط", "SIDEWAYS": "↔ عرضي"}.get(trend_info.get("coin_trend", "SIDEWAYS"), "↔ عرضي")

    return "\n".join([
        f"{trend_info.get('icon', '•')} {label}",
        f"  • السعر بالدولار (USD): {usd_text}",
        f"  • السعر بالمصري (EGP): {egp_text}",
        f"  • التغير 24 ساعة: {pct_text}",
        f"  • اتجاه السوق العام (ميل): {market_ar} ({trend_info.get('market_slope', 0.0):+.3f}%)",
        f"  • اتجاه العملة (ADX): {coin_ar} (ADX: {trend_info.get('coin_adx', 0.0):.1f})",
        f"  • الخلاصة: {trend_info.get('label', '')}",
    ])


def build_message(data: dict, trends_by_coin: dict[str, dict]) -> str:
    lines = [
        "📊 تقرير الأسعار وتحليل الاتجاه (ADX + Slope)",
        f"🕒 الوقت (توقيت مصر): {now_egypt_str()}",
        "────────────────────",
    ]
    for coin_id, label in COINS.items():
        lines.append(format_coin_block(label, data.get(coin_id), trends_by_coin.get(coin_id, {}), coin_id))

        lines.append("────────────────────")
    lines.append("📡 الأسعار: CoinGecko | الشموع والتحليل: Binance/Bybit/OKX")
    return "\n".join(lines)


def send_telegram_message(text: str, retries: int = 3, timeout_sec: int = 35) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        raise ValueError("BOT_TOKEN أو CHAT_ID غير مضبوط.")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    last_exc: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            response = requests.post(url, json={"chat_id": CHAT_ID, "text": text}, timeout=timeout_sec)
            if not response.ok:
                raise RuntimeError(f"Telegram API error {response.status_code}: {response.text}")
            return
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                print(f"[{now_egypt_str()}] محاولة إرسال تليجرام ({attempt}/{retries}) فشلت: {exc} — إعادة المحاولة...")
                time.sleep(3)

    raise RuntimeError(f"فشل إرسال رسالة تليجرام بعد {retries} محاولات: {last_exc}")
ENTRY_TP_PERCENT = 1.5
ENTRY_SL_PERCENT = 0.8
SIGNALS_STATE_FILE = "signals_state.json"


def load_signals_state():
    if os.path.exists(SIGNALS_STATE_FILE):
        with open(SIGNALS_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_signals_state(data):
    with open(SIGNALS_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    with open(SIGNALS_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def maybe_send_trade_setup(symbol: str, coin_label: str, trend_info: dict, coin_candles):
    if not coin_candles or len(coin_candles) < 2:
        return

    last_candle = coin_candles[-1]
    entry_price = float(last_candle[4]) if isinstance(last_candle, (list, tuple)) else float(last_candle)

    trend_label = trend_info.get("label", "")
    state = load_signals_state()
    prev_state = state.get(symbol)

    if "صعود متوافق" in trend_label and prev_state != "LONG":
        tp_price = entry_price * (1 + ENTRY_TP_PERCENT / 100)
        sl_price = entry_price * (1 - ENTRY_SL_PERCENT / 100)
        msg = (
            f"🟢 <b>صفقة مقترحة (LONG) — {coin_label}</b>\n"
            f"📍 الدخول (Entry): <code>{entry_price:.4f}</code>\n"
            f"🎯 الهدف (TP): <code>{tp_price:.4f}</code> (+{ENTRY_TP_PERCENT}%)\n"
            f"🛑 وقف الخسارة (SL): <code>{sl_price:.4f}</code> (-{ENTRY_SL_PERCENT}%)"
        )
        send_telegram_message(msg)
        state[symbol] = "LONG"
        save_signals_state(state)

    elif "هبوط متوافق" in trend_label and prev_state != "EXIT":
        msg = (
            f"🔴 <b>تنبيه خروج / إغلاق — {coin_label}</b>\n"
            f"🚪 السعر الحالي: <code>{entry_price:.4f}</code>"
        )
        send_telegram_message(msg)
        state[symbol] = "EXIT"
        save_signals_state(state)


def maybe_send_trade_setup(symbol: str, coin_label: str, trend_info: dict, coin_candles):
    if not coin_candles or len(coin_candles) < 2:
        return

    last_candle = coin_candles[-1]
    entry_price = float(last_candle[4]) if isinstance(last_candle, (list, tuple)) else float(last_candle)

    trend_label = trend_info.get("label", "")
    state = load_signals_state()
    prev_state = state.get(symbol)

    if "صعود متوافق" in trend_label and prev_state != "LONG":
        tp_price = entry_price * (1 + ENTRY_TP_PERCENT / 100)
        sl_price = entry_price * (1 - ENTRY_SL_PERCENT / 100)
        msg = (
            f"🟢 <b>صفقة مقترحة (LONG) — {coin_label}</b>\n"
            f"📍 الدخول (Entry): <code>{entry_price:.4f}</code>\n"
            f"🎯 الهدف (TP): <code>{tp_price:.4f}</code> (+{ENTRY_TP_PERCENT}%)\n"
            f"🛑 وقف الخسارة (SL): <code>{sl_price:.4f}</code> (-{ENTRY_SL_PERCENT}%)"
        )
        send_telegram_message(msg)
        state[symbol] = "LONG"
        save_signals_state(state)

    elif "هبوط متوافق" in trend_label and prev_state != "EXIT":
        msg = (
            f"🔴 <b>تنبيه خروج / إغلاق — {coin_label}</b>\n"
            f"🚪 السعر الحالي: <code>{entry_price:.4f}</code>"
        )
        send_telegram_message(msg)
        state[symbol] = "EXIT"
        save_signals_state(state)


def run_once() -> None:
    prices = fetch_prices(list(COINS.keys()), VS_CURRENCIES)

    market_candles = None
    try:
        market_candles = fetch_klines_with_fallback(MARKET_BENCHMARK_SYMBOL, KLINE_INTERVAL, KLINE_LIMIT)
    except Exception as exc:
        print(f"[{now_egypt_str()}] تحذير شموع السوق ({MARKET_BENCHMARK_SYMBOL}): {exc}")

    trends_by_coin: dict[str, dict] = {}
    for coin_id in COINS:
        symbol = BINANCE_SYMBOLS.get(coin_id)
        coin_candles = None
        if symbol:
            try:
                coin_candles = fetch_klines_with_fallback(symbol, KLINE_INTERVAL, KLINE_LIMIT)
            except Exception as exc:
                print(f"[{now_egypt_str()}] تحذير شموع {symbol}: {exc}")
        trends_by_coin[coin_id] = analyze_trend(market_candles, coin_candles)
maybe_send_trade_setup(symbol, COINS[coin_id], trends_by_coin[coin_id], coin_candles)

    send_telegram_message(build_message(prices, trends_by_coin))
    print(f"[{now_egypt_str()}] تم إرسال التقرير بنجاح.")


def main() -> None:
    print(f"[{now_egypt_str()}] تشغيل دورة واحدة للبوت...")
    run_once()


if __name__ == "__main__":
    main()
  
