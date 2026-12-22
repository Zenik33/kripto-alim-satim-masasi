
import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# =========================================================
# MASA TARAYICI 7.4
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# GERCEK EMIRLER KAPALI
# =========================================================

VERSION = "7.4"
BASE_URL = "https://data-api.binance.vision"

STATE_FILE = "paper_state.json"
STARTING_CASH = 100.0

REAL_ORDERS_ENABLED = False

MAX_WORKERS = 8
MAX_SYMBOLS = 120
MAX_POSITIONS = 5
MAX_POSITION_PCT = 0.20

FEE_RATE = 0.001
SLIPPAGE_RATE = 0.0005

DAILY_WEIGHT = 0.30
FOUR_HOUR_WEIGHT = 0.50
WEEKLY_WEIGHT = 0.20

MIN_DAILY_SCORE = 50
MIN_4H_SCORE = 58
MIN_COMBINED_SCORE = 72

RSI_MIN = 44
RSI_MAX = 68

MIN_VOLUME_RATIO = 0.90
MAX_DAILY_ATR_PCT = 7.5
MAX_4H_ATR_PCT = 4.5

MIN_NET_REWARD_RISK = 1.20

STOP_ATR_MULTIPLIER = 1.5
TARGET_ATR_MULTIPLIER = 2.5

SHADOW_HORIZONS = [4, 12, 24]
SHADOW_MAX_RECORDS = 1500

ALERT_COOLDOWN_HOURS = 6

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD", "USDP",
    "DAI", "USDE", "USDS", "PYUSD", "EURC", "USTC",
    "BFUSD", "USDD", "FRAX", "LUSD", "GUSD", "RLUSD",
    "USD1", "XUSD"
}

LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


# =========================================================
# GENEL YARDIMCILAR
# =========================================================

def now_utc():
    return datetime.now(timezone.utc)


def iso_now():
    return now_utc().isoformat()


def safe_float(value, default=0.0):
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError):
        pass
    return default


def clamp(value, low=0.0, high=100.0):
    return max(low, min(high, value))


def pct_change(a, b):
    if not b:
        return 0.0
    return ((a - b) / b) * 100.0


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def http_json(url, timeout=15):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "MasaTarayici/7.4"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def api_get(path, params=None):
    params = params or {}
    query = urllib.parse.urlencode(params)
    url = BASE_URL + path
    if query:
        url += "?" + query
    return http_json(url)


def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return False

    url = (
        "https://api.telegram.org/bot"
        + TELEGRAM_TOKEN
        + "/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "disable_web_page_preview": "true"
    }).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"}
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
            return bool(result.get("ok"))
    except Exception as exc:
        print("Telegram gönderim hatası:", exc)
        return False


# =========================================================
# KALICI SANAL PORTFOY
# =========================================================

def default_state():
    return {
        "version": VERSION,
        "created_at": iso_now(),
        "updated_at": iso_now(),
        "initial_cash": STARTING_CASH,
        "cash": STARTING_CASH,
        "positions": [],
        "trades": [],
        "history": [],
        "last_alerts": {},
        "shadow_history": [],
        "shadow_snapshots": [],
        "performance": {}
    }


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError("Portföy dosyası sözlük formatında değil.")

        # Mevcut kayıtları silmeden eksik alanları ekle.
        defaults = default_state()
        for key, value in defaults.items():
            if key not in state:
                state[key] = value

        if not isinstance(state.get("positions"), list):
            state["positions"] = []

        if not isinstance(state.get("trades"), list):
            state["trades"] = []

        if not isinstance(state.get("history"), list):
            state["history"] = []

        if not isinstance(state.get("last_alerts"), dict):
            state["last_alerts"] = {}

        if not isinstance(state.get("shadow_history"), list):
            state["shadow_history"] = []

        if not isinstance(state.get("shadow_snapshots"), list):
            state["shadow_snapshots"] = []

        state["version"] = VERSION
        return state

    except Exception as exc:
        # Bozuk dosyanın üzerine yazıp eski veriyi kaybetme.
        raise RuntimeError(
            "paper_state.json okunamadı. Dosya korunuyor. Hata: "
            + str(exc)
        )


def save_state(state):
    state["updated_at"] = iso_now()

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)

    os.replace(temporary, STATE_FILE)


# =========================================================
# BINANCE SPOT VERILERI
# =========================================================

def get_exchange_symbols():
    data = api_get("/api/v3/exchangeInfo")
    symbols = []

    for item in data.get("symbols", []):
        if item.get("status") != "TRADING":
            continue

        if item.get("isSpotTradingAllowed") is False:
            continue

        symbol = item.get("symbol", "")
        base = item.get("baseAsset", "")
        quote = item.get("quoteAsset", "")

        if quote not in ("USDT", "TRY"):
            continue

        if base in EXCLUDED_BASES:
            continue

        if base.endswith(LEVERAGED_SUFFIXES):
            continue

        if not symbol:
            continue

        symbols.append({
            "symbol": symbol,
            "base": base,
            "quote": quote
        })

    return symbols


def get_ticker_prices():
    data = api_get("/api/v3/ticker/price")
    return {
        item["symbol"]: safe_float(item["price"])
        for item in data
        if safe_float(item.get("price")) > 0
    }


def get_usdt_try(prices):
    value = prices.get("USDTTRY")
    if value and value > 0:
        return value

    return 0.0


def get_klines(symbol, interval, limit=120):
    data = api_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit
        }
    )

    candles = []
    for row in data:
        candles.append({
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5])
        })

    return candles


# =========================================================
# TEKNIK GOSTERGELER
# =========================================================

def ema(values, period):
    if len(values) < period:
        return []

    multiplier = 2 / (period + 1)
    result = [sum(values[:period]) / period]

    for value in values[period:]:
        result.append(
            (value - result[-1]) * multiplier + result[-1]
        )

    return result


def calculate_rsi(values, period=14):
    if len(values) <= period:
        return 50.0

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate_atr(candles, period=14):
    if len(candles) <= period:
        return 0.0

    true_ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"])
        )
        true_ranges.append(tr)

    recent = true_ranges[-period:]
    return sum(recent) / len(recent) if recent else 0.0


def calculate_macd(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    if not fast or not slow:
        return 0.0

    offset = len(values) - len(fast)
    macd_values = []

    for i in range(len(slow)):
        fast_index = i + (len(fast) - len(slow))
        if fast_index >= 0:
            macd_values.append(fast[fast_index] - slow[i])

    if len(macd_values) < 2:
        return 0.0

    return macd_values[-1] - macd_values[-2]


def calculate_volume_ratio(candles):
    if len(candles) < 21:
        return 0.0

    previous = candles[-21:-1]
    average = sum(c["volume"] for c in previous) / len(previous)

    if average <= 0:
        return 0.0

    return candles[-1]["volume"] / average


# =========================================================
# ZAMAN DILIMI PUANLAMASI
# =========================================================

def analyze_timeframe(candles):
    if len(candles) < 60:
        return None

    closes = [c["close"] for c in candles]
    current = closes[-1]

    ema20_values = ema(closes, 20)
    ema50_values = ema(closes, 50)

    if not ema20_values or not ema50_values:
        return None

    ema20_now = ema20_values[-1]
    ema50_now = ema50_values[-1]

    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)
    atr_pct = (atr / current * 100) if current else 0
    volume_ratio = calculate_volume_ratio(candles)
    macd_change = calculate_macd(closes)

    momentum_5 = pct_change(closes[-1], closes[-6])
    momentum_10 = pct_change(closes[-1], closes[-11])

    score = 50.0
    reasons = []

    if current > ema20_now:
        score += 9
        reasons.append("Fiyat EMA20 üzerinde")
    else:
        score -= 8

    if ema20_now > ema50_now:
        score += 12
        reasons.append("EMA20 güçlü")
    else:
        score -= 10

    if len(ema20_values) >= 5 and ema20_values[-1] > ema20_values[-5]:
        score += 7
        reasons.append("EMA20 yükseliyor")

    if 48 <= rsi <= 65:
        score += 9
    elif 44 <= rsi < 48 or 65 < rsi <= 68:
        score += 4
    elif rsi > 75:
        score -= 12
    elif rsi < 35:
        score -= 10

    if macd_change > 0:
        score += 7
        reasons.append("MACD ivmesi pozitif")
    else:
        score -= 4

    if momentum_5 > 0:
        score += 5
    else:
        score -= 4

    if momentum_10 > 0:
        score += 5
    else:
        score -= 3

    if volume_ratio >= 1.5:
        score += 8
        reasons.append("Hacim güçlü")
    elif volume_ratio >= MIN_VOLUME_RATIO:
        score += 3
    else:
        score -= 8

    score = clamp(score)

    return {
        "score": round(score, 2),
        "rsi": round(rsi, 2),
        "atr": atr,
        "atr_pct": round(atr_pct, 3),
        "volume_ratio": round(volume_ratio, 3),
        "momentum_5": round(momentum_5, 3),
        "momentum_10": round(momentum_10, 3),
        "price": current,
        "ema20": ema20_now,
        "ema50": ema50_now,
        "reasons": reasons
    }


# =========================================================
# ISLEM MALIYETI VE ODUL/RISK
# =========================================================

def calculate_trade_levels(price, atr):
    if price <= 0 or atr <= 0:
        return None

    stop_distance = atr * STOP_ATR_MULTIPLIER
    target_distance = atr * TARGET_ATR_MULTIPLIER

    entry_price = price * (1 + SLIPPAGE_RATE)
    exit_stop = (price - stop_distance) * (1 - SLIPPAGE_RATE)
    exit_target = (price + target_distance) * (1 - SLIPPAGE_RATE)

    if exit_stop <= 0 or entry_price <= 0:
        return None

    risk_pct = (
        (entry_price - exit_stop) / entry_price
    ) + (2 * FEE_RATE)

    reward_pct = (
        (exit_target - entry_price) / entry_price
    ) - (2 * FEE_RATE)

    if risk_pct <= 0:
        return None

    net_rr = reward_pct / risk_pct

    return {
        "entry": entry_price,
        "stop": exit_stop,
        "target": exit_target,
        "net_rr": net_rr,
        "risk_pct": risk_pct,
        "reward_pct": reward_pct
    }


# =========================================================
# GOLGE SINYAL SISTEMI
# =========================================================

def add_shadow_signal(state, candidate):
    record = {
        "id": (
            candidate["symbol"]
            + "_"
            + str(int(time.time()))
        ),
        "symbol": candidate["symbol"],
        "created_at": iso_now(),
        "entry_price": candidate["price"],
        "score": candidate["combined_score"],
        "daily_score": candidate["daily"]["score"],
        "four_hour_score": candidate["four_hour"]["score"],
        "weekly_score": candidate["weekly"]["score"],
        "rsi": candidate["four_hour"]["rsi"],
        "volume_ratio": candidate["four_hour"]["volume_ratio"],
        "atr_pct": candidate["four_hour"]["atr_pct"],
        "net_rr": candidate["levels"]["net_rr"],
        "snapshots": {},
        "completed": False
    }

    state["shadow_history"].append(record)

    if len(state["shadow_history"]) > SHADOW_MAX_RECORDS:
        state["shadow_history"] = state["shadow_history"][
            -SHADOW_MAX_RECORDS:
        ]


def update_shadow_signals(state, prices):
    current_time = now_utc()

    for record in state["shadow_history"]:
        if record.get("completed"):
            continue

        created = parse_time(record.get("created_at"))
        if not created:
            continue

        symbol = record.get("symbol")
        current_price = prices.get(symbol)

        if not current_price:
            continue

        elapsed = (current_time - created).total_seconds() / 3600

        snapshots = record.setdefault("snapshots", {})

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)

            if elapsed >= horizon and key not in snapshots:
                entry = safe_float(record.get("entry_price"))

                if entry <= 0:
                    continue

                snapshots[key] = {
                    "checked_at": iso_now(),
                    "price": current_price,
                    "change_pct": round(
                        pct_change(current_price, entry), 4
                    )
                }

        if all(str(h) in snapshots for h in SHADOW_HORIZONS):
            record["completed"] = True


def shadow_performance(state):
    records = state.get("shadow_history", [])
    output = {}

    for horizon in SHADOW_HORIZONS:
        key = str(horizon)
        values = []

        for record in records:
            snapshot = record.get("snapshots", {}).get(key)
            if snapshot:
                values.append(safe_float(snapshot.get("change_pct")))

        if not values:
            output[key] = {
                "count": 0,
                "win_rate": 0,
                "average": 0
            }
            continue

        wins = sum(1 for value in values if value > 0)

        output[key] = {
            "count": len(values),
            "win_rate": round(wins / len(values) * 100, 1),
            "average": round(sum(values) / len(values), 3)
        }

    return output


# =========================================================
# SANAL PORTFOY ISLEMLERI
# =========================================================

def portfolio_value(state, prices):
    total = safe_float(state.get("cash"))

    for position in state.get("positions", []):
        symbol = position.get("symbol")
        price = prices.get(symbol, safe_float(position.get("entry_price")))
        quantity = safe_float(position.get("quantity"))
        total += quantity * price

    return total


def open_paper_position(state, candidate, usdt_try):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Gerçek emir sistemi kesinlikle kapalı olmalı.")

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    symbol = candidate["symbol"]

    if any(p.get("symbol") == symbol for p in state["positions"]):
        return False

    cash = safe_float(state.get("cash"))
    allocation = min(
        cash,
        STARTING_CASH * MAX_POSITION_PCT
    )

    if allocation <= 1:
        return False

    quote = candidate["quote"]

    if quote == "USDT":
        conversion = usdt_try
    else:
        conversion = 1.0

    if conversion <= 0:
        return False

    entry_price = candidate["levels"]["entry"]
    price_try = entry_price * conversion

    if price_try <= 0:
        return False

    quantity = (
        allocation / price_try
    ) / (1 + FEE_RATE)

    if quantity <= 0:
        return False

    position = {
        "symbol": symbol,
        "base": candidate["base"],
        "quote": quote,
        "quantity": quantity,
        "entry_price": entry_price,
        "entry_price_try": price_try,
        "entry_value_try": allocation,
        "entry_fee_try": allocation * FEE_RATE,
        "stop_price": candidate["levels"]["stop"],
        "target_price": candidate["levels"]["target"],
        "opened_at": iso_now(),
        "score": candidate["combined_score"],
        "net_rr": candidate["levels"]["net_rr"],
        "highest_price": entry_price
    }

    state["cash"] = cash - allocation
    state["positions"].append(position)

    state["history"].append({
        "event": "OPEN",
        "symbol": symbol,
        "time": iso_now(),
        "amount_try": allocation,
        "score": candidate["combined_score"]
    })

    return True


def close_paper_position(state, position, market_price, reason, usdt_try):
    quote = position.get("quote", "TRY")
    conversion = usdt_try if quote == "USDT" else 1.0

    if conversion <= 0:
        return False

    quantity = safe_float(position.get("quantity"))
    entry_value = safe_float(position.get("entry_value_try"))
    entry_fee = safe_float(position.get("entry_fee_try"))

    exit_price = market_price * (1 - SLIPPAGE_RATE)
    gross_value = quantity * exit_price * conversion
    exit_fee = gross_value * FEE_RATE

    net_value = gross_value - exit_fee
    pnl = net_value - entry_value - entry_fee

    state["cash"] = safe_float(state.get("cash")) + net_value

    trade = {
        "symbol": position.get("symbol"),
        "opened_at": position.get("opened_at"),
        "closed_at": iso_now(),
        "entry_price": position.get("entry_price"),
        "exit_price": market_price,
        "entry_value_try": entry_value,
        "exit_value_try": net_value,
        "pnl_try": round(pnl, 4),
        "pnl_pct": round(
            (pnl / entry_value * 100) if entry_value else 0,
            3
        ),
        "reason": reason,
        "score": position.get("score")
    }

    state["trades"].append(trade)

    state["history"].append({
        "event": "CLOSE",
        "symbol": position.get("symbol"),
        "time": iso_now(),
        "pnl_try": round(pnl, 4),
        "reason": reason
    })

    return True


def manage_positions(state, prices, usdt_try):
    remaining = []
    messages = []

    for position in state["positions"]:
        symbol = position.get("symbol")
        price = prices.get(symbol)

        if not price:
            remaining.append(position)
            continue

        stop = safe_float(position.get("stop_price"))
        target = safe_float(position.get("target_price"))

        highest = max(
            safe_float(position.get("highest_price")),
            price
        )
        position["highest_price"] = highest

        reason = None

        if price <= stop:
            reason = "ZARAR KES"

        elif price >= target:
            reason = "HEDEF"

        if reason:
            close_paper_position(
                state,
                position,
                price,
                reason,
                usdt_try
            )

            last_trade = state["trades"][-1]
            messages.append(
                "SANAL ISLEM KAPANDI\n"
                + symbol
                + "\nNeden: " + reason
                + "\nSonuç: "
                + str(last_trade["pnl_try"])
                + " TL"
            )
        else:
            remaining.append(position)

    state["positions"] = remaining
    return messages


# =========================================================
# ADAY ANALIZI
# =========================================================

def analyze_symbol(item):
    symbol = item["symbol"]

    try:
        daily_candles = get_klines(symbol, "1d", 100)
        four_hour_candles = get_klines(symbol, "4h", 100)
        weekly_candles = get_klines(symbol, "1w", 100)

        daily = analyze_timeframe(daily_candles)
        four_hour = analyze_timeframe(four_hour_candles)
        weekly = analyze_timeframe(weekly_candles)

        if not daily or not four_hour or not weekly:
            return None

        price = four_hour["price"]

        combined = (
            daily["score"] * DAILY_WEIGHT
            + four_hour["score"] * FOUR_HOUR_WEIGHT
            + weekly["score"] * WEEKLY_WEIGHT
        )

        reasons = []

        if daily["score"] < MIN_DAILY_SCORE:
            reasons.append("Günlük puan yetersiz")

        if four_hour["score"] < MIN_4H_SCORE:
            reasons.append("4 saatlik puan yetersiz")

        if combined < MIN_COMBINED_SCORE:
            reasons.append("Birleşik puan yetersiz")

        if not RSI_MIN <= four_hour["rsi"] <= RSI_MAX:
            reasons.append("RSI filtresi")

        if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
            reasons.append("Hacim filtresi")

        if daily["atr_pct"] > MAX_DAILY_ATR_PCT:
            reasons.append("Günlük volatilite yüksek")

        if four_hour["atr_pct"] > MAX_4H_ATR_PCT:
            reasons.append("4 saatlik volatilite yüksek")

        levels = calculate_trade_levels(
            price,
            four_hour["atr"]
        )

        if not levels:
            reasons.append("Risk seviyesi hesaplanamadı")
        elif levels["net_rr"] < MIN_NET_REWARD_RISK:
            reasons.append("Net ödül/risk yetersiz")

        return {
            "symbol": symbol,
            "base": item["base"],
            "quote": item["quote"],
            "price": price,
            "daily": daily,
            "four_hour": four_hour,
            "weekly": weekly,
            "combined_score": round(combined, 2),
            "levels": levels,
            "rejections": reasons,
            "approved": len(reasons) == 0
        }

    except Exception:
        return None


# =========================================================
# PERFORMANS ANALIZI
# =========================================================

def calculate_performance(state):
    trades = state.get("trades", [])

    wins = [
        t for t in trades
        if safe_float(t.get("pnl_try")) > 0
    ]

    losses = [
        t for t in trades
        if safe_float(t.get("pnl_try")) < 0
    ]

    total_profit = sum(
        safe_float(t.get("pnl_try")) for t in wins
    )

    total_loss = abs(sum(
        safe_float(t.get("pnl_try")) for t in losses
    ))

    count = len(trades)

    win_rate = (
        len(wins) / count * 100
        if count else 0
    )

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else (999 if total_profit > 0 else 0)
    )

    expectancy = (
        sum(safe_float(t.get("pnl_try")) for t in trades) / count
        if count else 0
    )

    return {
        "closed": count,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(win_rate, 1),
        "profit_factor": round(profit_factor, 3),
        "expectancy": round(expectancy, 4),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4)
    }


def rejection_statistics(results):
    counts = {}

    for result in results:
        for reason in result.get("rejections", []):
            counts[reason] = counts.get(reason, 0) + 1

    return counts


# =========================================================
# TELEGRAM RAPORU
# =========================================================

def build_report(state, results, prices, usdt_try):
    approved = [
        r for r in results
        if r and r.get("approved")
    ]

    analyzed = [r for r in results if r]

    approved.sort(
        key=lambda x: x["combined_score"],
        reverse=True
    )

    performance = calculate_performance(state)
    shadow = shadow_performance(state)

    value = portfolio_value(state, prices)

    initial = safe_float(
        state.get("initial_cash"),
        STARTING_CASH
    )

    total_pnl = value - initial

    lines = [
        "MASA TARAYICI " + VERSION,
        "Saat: " + now_utc().strftime("%Y-%m-%d %H:%M UTC"),
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "--------------------------------",
        "Taranan: " + str(len(results)),
        "Analiz edilen: " + str(len(analyzed)),
        "Birleşik AL adayı: " + str(len(approved)),
        "Açık sanal pozisyon: " + str(len(state["positions"])),
        "--------------------------------",
        "SANAL PORTFOY",
        "Nakit: %.2f TL" % safe_float(state.get("cash")),
        "Toplam değer: %.2f TL" % value,
        "Toplam sonuç: %.2f TL" % total_pnl,
        "--------------------------------",
        "ISLEM PERFORMANSI",
        "Kapanan: " + str(performance["closed"]),
        "Kâr / Zarar: %s / %s" % (
            performance["wins"],
            performance["losses"]
        ),
        "Başarı oranı: %%%s" % performance["win_rate"],
        "Kâr faktörü: " + str(performance["profit_factor"]),
        "İşlem başına sonuç: %.4f TL" % performance["expectancy"],
        "--------------------------------",
        "GOLGE SINYAL TAKIBI"
    ]

    for horizon in SHADOW_HORIZONS:
        item = shadow[str(horizon)]
        lines.append(
            "%s saat: %s kayıt | Başarı %%%s | Ortalama %s%%"
            % (
                horizon,
                item["count"],
                item["win_rate"],
                item["average"]
            )
        )

    lines.append("--------------------------------")

    if approved:
        lines.append("ONAYLANAN ADAYLAR")

        for item in approved[:8]:
            lines.append(
                item["symbol"]
                + " | Puan: "
                + str(item["combined_score"])
                + " | Net O/R: %.2f" % item["levels"]["net_rr"]
                + " | RSI: %.1f" % item["four_hour"]["rsi"]
            )
    else:
        lines.append("Bu taramada birleşik AL sinyali yok.")

    lines.append("--------------------------------")
    lines.append("EN ÇOK RED NEDENLERİ")

    rejection_counts = rejection_statistics(analyzed)
    sorted_rejections = sorted(
        rejection_counts.items(),
        key=lambda x: x[1],
        reverse=True
    )

    if sorted_rejections:
        for reason, count in sorted_rejections[:5]:
            lines.append(reason + ": " + str(count))
    else:
        lines.append("Red kaydı yok.")

    lines.append("--------------------------------")

    return "\n".join(lines)


# =========================================================
# ANA TARAMA
# =========================================================

def main():
    print("Masa Tarayıcı", VERSION, "başlıyor.")

    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik kilidi: Gerçek emirler bu sürümde kapalı olmalıdır."
        )

    state = load_state()

    try:
        symbols = get_exchange_symbols()
        prices = get_ticker_prices()
        usdt_try = get_usdt_try(prices)

        if usdt_try <= 0:
            raise RuntimeError(
                "USDTTRY kuru alınamadı. Portföy işlemleri durduruldu."
            )

        # İşlem gören ve fiyatı bulunan pariteleri seç.
        symbols = [
            item for item in symbols
            if item["symbol"] in prices
        ]

        # Hacme göre ilk pariteleri seç.
        ticker_data = api_get("/api/v3/ticker/24hr")
        volumes = {
            item["symbol"]: safe_float(item.get("quoteVolume"))
            for item in ticker_data
        }

        symbols.sort(
            key=lambda item: volumes.get(item["symbol"], 0),
            reverse=True
        )

        symbols = symbols[:MAX_SYMBOLS]

        # Önce açık pozisyonları kontrol et.
        close_messages = manage_positions(
            state,
            prices,
            usdt_try
        )

        for message in close_messages:
            telegram_send(message)

        results = []

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=MAX_WORKERS
        ) as executor:
            futures = [
                executor.submit(analyze_symbol, item)
                for item in symbols
            ]

            for future in concurrent.futures.as_completed(futures):
                try:
                    result = future.result()
                    if result:
                        results.append(result)
                except Exception:
                    continue

        # Gölge kayıtları güncelle.
        update_shadow_signals(state, prices)

        # Yeni gölge sinyallerini kaydet.
        for result in results:
            if result.get("approved"):
                add_shadow_signal(state, result)

        # Sinyal bildirimleri ve sanal pozisyon açılışı.
        approved = [
            r for r in results
            if r.get("approved")
        ]

        approved.sort(
            key=lambda x: x["combined_score"],
            reverse=True
        )

        for candidate in approved:
            symbol = candidate["symbol"]

            last_alert = parse_time(
                state["last_alerts"].get(symbol)
            )

            if last_alert:
                hours = (
                    now_utc() - last_alert
                ).total_seconds() / 3600

                if hours < ALERT_COOLDOWN_HOURS:
                    continue

            opened = open_paper_position(
                state,
                candidate,
                usdt_try
            )

            if opened:
                state["last_alerts"][symbol] = iso_now()

                telegram_send(
                    "SANAL AL İŞLEMİ\n"
                    + symbol
                    + "\nPuan: "
                    + str(candidate["combined_score"])
                    + "\nNet ödül/risk: %.2f" % candidate["levels"]["net_rr"]
                    + "\nSanal portföyde işlem açıldı."
                )

            # Aynı taramada tek yeni pozisyon aç.
            if opened:
                break

        report = build_report(
            state,
            results,
            prices,
            usdt_try
        )

        print(report)
        telegram_send(report)

        state["performance"] = calculate_performance(state)
        save_state(state)

        print("Tarama tamamlandı.")

    except Exception as exc:
        # Hata durumunda mevcut portföy dosyasını koru.
        print("Tarama hatası:", repr(exc))

        try:
            save_state(state)
        except Exception as save_exc:
            print("Portföy kaydedilemedi:", repr(save_exc))

        telegram_send(
            "MASA TARAYICI " + VERSION
            + "\nTarama hatası oluştu.\n"
            + str(exc)[:500]
        )


if __name__ == "__main__":
    main()
