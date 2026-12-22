
import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# =========================================================
# MASA TARAYICI 7.5
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# MUHASEBE VE PERFORMANS DUZELTMELERI
# GERCEK EMIRLER KAPALI
# =========================================================

VERSION = "7.5"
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
SHADOW_SYMBOL_COOLDOWN_HOURS = 4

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
        result = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except Exception:
        return None


def http_json(url, timeout=15):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "MasaTarayici/7.5"}
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(
            response.read().decode("utf-8")
        )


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
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        }
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

            return bool(result.get("ok"))

    except Exception as exc:
        print("Telegram gönderim hatası:", repr(exc))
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
            raise ValueError(
                "Portföy dosyası sözlük formatında değil."
            )

        defaults = default_state()

        for key, value in defaults.items():
            if key not in state:
                state[key] = value

        list_fields = [
            "positions",
            "trades",
            "history",
            "shadow_history",
            "shadow_snapshots"
        ]

        for field in list_fields:
            if not isinstance(state.get(field), list):
                state[field] = []

        if not isinstance(state.get("last_alerts"), dict):
            state["last_alerts"] = {}

        if not isinstance(state.get("performance"), dict):
            state["performance"] = {}

        state["initial_cash"] = safe_float(
            state.get("initial_cash"),
            STARTING_CASH
        )

        state["cash"] = safe_float(
            state.get("cash"),
            STARTING_CASH
        )

        # Eski kayıtlar korunur.
        # Eski pozisyonların giriş maliyeti, açılışta
        # nakitten düşülen toplam tutar olarak kabul edilir.
        for position in state["positions"]:
            if "entry_total_cost_try" not in position:
                position["entry_total_cost_try"] = safe_float(
                    position.get("entry_value_try")
                )

        state["version"] = VERSION

        return state

    except Exception as exc:
        raise RuntimeError(
            "paper_state.json okunamadı. Dosya korunuyor. Hata: "
            + str(exc)
        )


def save_state(state):
    state["updated_at"] = iso_now()

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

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

    result = {}

    for item in data:
        symbol = item.get("symbol")
        price = safe_float(item.get("price"))

        if symbol and price > 0:
            result[symbol] = price

    return result


def get_usdt_try(prices):
    value = safe_float(prices.get("USDTTRY"))

    if value > 0:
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

    result = [
        sum(values[:period]) / period
    ]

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
        avg_gain = (
            (avg_gain * (period - 1)) + gains[i]
        ) / period

        avg_loss = (
            (avg_loss * (period - 1)) + losses[i]
        ) / period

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

    return (
        sum(recent) / len(recent)
        if recent else 0.0
    )


def calculate_macd(values):
    fast = ema(values, 12)
    slow = ema(values, 26)

    if not fast or not slow:
        return 0.0

    macd_values = []

    for i in range(len(slow)):
        fast_index = i + (len(fast) - len(slow))

        if fast_index >= 0:
            macd_values.append(
                fast[fast_index] - slow[i]
            )

    if len(macd_values) < 2:
        return 0.0

    return macd_values[-1] - macd_values[-2]


def calculate_volume_ratio(candles):
    if len(candles) < 21:
        return 0.0

    previous = candles[-21:-1]

    average = (
        sum(c["volume"] for c in previous)
        / len(previous)
    )

    if average <= 0:
        return 0.0

    return candles[-1]["volume"] / average


# =========================================================
# ZAMAN DILIMI PUANLAMASI
# =========================================================

def analyze_timeframe(candles):
    if len(candles) < 60:
        return None

    closes = [
        c["close"] for c in candles
    ]

    current = closes[-1]

    if current <= 0:
        return None

    ema20_values = ema(closes, 20)
    ema50_values = ema(closes, 50)

    if not ema20_values or not ema50_values:
        return None

    ema20_now = ema20_values[-1]
    ema50_now = ema50_values[-1]

    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)

    atr_pct = (
        atr / current * 100
        if current else 0
    )

    volume_ratio = calculate_volume_ratio(candles)
    macd_change = calculate_macd(closes)

    momentum_5 = pct_change(
        closes[-1],
        closes[-6]
    )

    momentum_10 = pct_change(
        closes[-1],
        closes[-11]
    )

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

    if (
        len(ema20_values) >= 5
        and ema20_values[-1] > ema20_values[-5]
    ):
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

    exit_stop = (
        price - stop_distance
    ) * (1 - SLIPPAGE_RATE)

    exit_target = (
        price + target_distance
    ) * (1 - SLIPPAGE_RATE)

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
    symbol = candidate["symbol"]
    current_time = now_utc()

    # Aynı sembolde dört saat içinde tekrarlı kayıt oluşturma.
    for old_record in reversed(state["shadow_history"]):
        if old_record.get("symbol") != symbol:
            continue

        old_time = parse_time(
            old_record.get("created_at")
        )

        if not old_time:
            continue

        elapsed = (
            current_time - old_time
        ).total_seconds() / 3600

        if elapsed < SHADOW_SYMBOL_COOLDOWN_HOURS:
            return False

        break

    record = {
        "id": (
            symbol
            + "_"
            + str(time.time_ns())
        ),
        "symbol": symbol,
        "created_at": current_time.isoformat(),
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

    return True


def update_shadow_signals(state, prices):
    current_time = now_utc()

    for record in state["shadow_history"]:
        if record.get("completed"):
            continue

        created = parse_time(
            record.get("created_at")
        )

        if not created:
            continue

        symbol = record.get("symbol")
        current_price = safe_float(
            prices.get(symbol)
        )

        if current_price <= 0:
            continue

        elapsed = (
            current_time - created
        ).total_seconds() / 3600

        entry = safe_float(
            record.get("entry_price")
        )

        if entry <= 0:
            continue

        snapshots = record.setdefault(
            "snapshots",
            {}
        )

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)

            # Sadece ilgili süre gerçekten dolduğunda ölç.
            if elapsed >= horizon and key not in snapshots:
                snapshots[key] = {
                    "checked_at": current_time.isoformat(),
                    "price": current_price,
                    "change_pct": round(
                        pct_change(current_price, entry),
                        4
                    )
                }

        if all(
            str(horizon) in snapshots
            for horizon in SHADOW_HORIZONS
        ):
            record["completed"] = True


def shadow_performance(state):
    records = state.get("shadow_history", [])
    output = {}

    current_time = now_utc()

    for horizon in SHADOW_HORIZONS:
        key = str(horizon)

        values = []
        pending = 0

        for record in records:
            snapshot = record.get(
                "snapshots", {}
            ).get(key)

            if snapshot is not None:
                value = safe_float(
                    snapshot.get("change_pct"),
                    None
                )

                if value is not None:
                    values.append(value)

                continue

            created = parse_time(
                record.get("created_at")
            )

            if not created:
                continue

            elapsed = (
                current_time - created
            ).total_seconds() / 3600

            if elapsed < horizon:
                pending += 1

        if not values:
            output[key] = {
                "count": 0,
                "pending": pending,
                "win_rate": 0,
                "average": 0
            }
            continue

        wins = sum(
            1 for value in values
            if value > 0
        )

        output[key] = {
            "count": len(values),
            "pending": pending,
            "win_rate": round(
                wins / len(values) * 100,
                1
            ),
            "average": round(
                sum(values) / len(values),
                3
            )
        }

    return output


# =========================================================
# SANAL PORTFOY ISLEMLERI
# =========================================================

def portfolio_value(state, prices, usdt_try):
    # Nakit zaten TL cinsindendir.
    total = safe_float(
        state.get("cash")
    )

    for position in state.get("positions", []):
        symbol = position.get("symbol")

        price = safe_float(
            prices.get(symbol),
            safe_float(position.get("entry_price"))
        )

        quantity = safe_float(
            position.get("quantity")
        )

        quote = position.get("quote", "TRY")

        if quote == "USDT":
            conversion = usdt_try
        else:
            conversion = 1.0

        if price > 0 and quantity > 0 and conversion > 0:
            total += quantity * price * conversion

    return total


def open_paper_position(state, candidate, usdt_try):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gerçek emir sistemi kesinlikle kapalı olmalı."
        )

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    symbol = candidate["symbol"]

    if any(
        p.get("symbol") == symbol
        for p in state["positions"]
    ):
        return False

    cash = safe_float(
        state.get("cash")
    )

    allocation = min(
        cash,
        STARTING_CASH * MAX_POSITION_PCT
    )

    if allocation <= 1:
        return False

    quote = candidate["quote"]

    conversion = (
        usdt_try
        if quote == "USDT"
        else 1.0
    )

    if conversion <= 0:
        return False

    entry_price = safe_float(
        candidate["levels"]["entry"]
    )

    price_try = entry_price * conversion

    if price_try <= 0:
        return False

    # Allocation, komisyon dahil toplam giriş maliyetidir.
    quantity = (
        allocation / price_try
    ) / (1 + FEE_RATE)

    if quantity <= 0:
        return False

    entry_notional_try = (
        quantity * entry_price * conversion
    )

    entry_fee_try = (
        entry_notional_try * FEE_RATE
    )

    total_entry_cost_try = (
        entry_notional_try + entry_fee_try
    )

    # Yuvarlama farkı nedeniyle tahsisi aşma.
    if total_entry_cost_try > allocation:
        quantity *= (
            allocation / total_entry_cost_try
        )

        entry_notional_try = (
            quantity * entry_price * conversion
        )

        entry_fee_try = (
            entry_notional_try * FEE_RATE
        )

        total_entry_cost_try = (
            entry_notional_try + entry_fee_try
        )

    position = {
        "symbol": symbol,
        "base": candidate["base"],
        "quote": quote,
        "quantity": quantity,
        "entry_price": entry_price,
        "entry_price_try": price_try,
        "entry_value_try": entry_notional_try,
        "entry_fee_try": entry_fee_try,
        "entry_total_cost_try": total_entry_cost_try,
        "stop_price": candidate["levels"]["stop"],
        "target_price": candidate["levels"]["target"],
        "opened_at": iso_now(),
        "score": candidate["combined_score"],
        "net_rr": candidate["levels"]["net_rr"],
        "highest_price": entry_price
    }

    state["cash"] = cash - total_entry_cost_try
    state["positions"].append(position)

    state["history"].append({
        "event": "OPEN",
        "symbol": symbol,
        "time": iso_now(),
        "amount_try": round(total_entry_cost_try, 4),
        "score": candidate["combined_score"]
    })

    return True


def close_paper_position(
    state,
    position,
    market_price,
    reason,
    usdt_try
):
    quote = position.get("quote", "TRY")

    conversion = (
        usdt_try
        if quote == "USDT"
        else 1.0
    )

    if conversion <= 0 or market_price <= 0:
        return False

    quantity = safe_float(
        position.get("quantity")
    )

    if quantity <= 0:
        return False

    # Yeni kayıtlarda toplam maliyet açıkça saklanır.
    # Eski kayıtlarda entry_value_try zaten nakitten
    # düşülen toplam tahsis tutarıdır.
    entry_total_cost = safe_float(
        position.get(
            "entry_total_cost_try",
            position.get("entry_value_try")
        )
    )

    if entry_total_cost <= 0:
        print(
            "Pozisyon kapanmadı; giriş maliyeti okunamadı:",
            position.get("symbol")
        )
        return False

    exit_price = (
        market_price * (1 - SLIPPAGE_RATE)
    )

    gross_value = (
        quantity * exit_price * conversion
    )

    exit_fee = gross_value * FEE_RATE
    net_value = gross_value - exit_fee

    # PNL: çıkışta ele geçen net tutar - girişte
    # nakitten düşülen toplam maliyet.
    pnl = net_value - entry_total_cost

    state["cash"] = (
        safe_float(state.get("cash"))
        + net_value
    )

    pnl_pct = (
        pnl / entry_total_cost * 100
        if entry_total_cost > 0
        else 0
    )

    trade = {
        "symbol": position.get("symbol"),
        "opened_at": position.get("opened_at"),
        "closed_at": iso_now(),
        "entry_price": position.get("entry_price"),
        "exit_price": market_price,
        "entry_value_try": round(
            safe_float(position.get("entry_value_try")),
            4
        ),
        "entry_fee_try": round(
            safe_float(position.get("entry_fee_try")),
            4
        ),
        "entry_total_cost_try": round(
            entry_total_cost,
            4
        ),
        "exit_value_try": round(net_value, 4),
        "exit_fee_try": round(exit_fee, 4),
        "pnl_try": round(pnl, 4),
        "pnl_pct": round(pnl_pct, 3),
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

    return trade


def manage_positions(state, prices, usdt_try):
    remaining = []
    messages = []

    for position in state["positions"]:
        symbol = position.get("symbol")

        price = safe_float(
            prices.get(symbol)
        )

        if price <= 0:
            remaining.append(position)
            continue

        stop = safe_float(
            position.get("stop_price")
        )

        target = safe_float(
            position.get("target_price")
        )

        highest = max(
            safe_float(position.get("highest_price")),
            price
        )

        position["highest_price"] = highest

        reason = None

        if stop > 0 and price <= stop:
            reason = "ZARAR KES"

        elif target > 0 and price >= target:
            reason = "HEDEF"

        if not reason:
            remaining.append(position)
            continue

        trade = close_paper_position(
            state,
            position,
            price,
            reason,
            usdt_try
        )

        if not trade:
            # Kapanış yapılamadıysa pozisyon korunur.
            remaining.append(position)
            continue

        messages.append(
            "SANAL ISLEM KAPANDI\n"
            + symbol
            + "\nNeden: " + reason
            + "\nSonuç: %.4f TL" % trade["pnl_try"]
            + "\nSonuç oranı: %.3f%%" % trade["pnl_pct"]
        )

    state["positions"] = remaining

    return messages


# =========================================================
# ADAY ANALIZI
# =========================================================

def analyze_symbol(item):
    symbol = item["symbol"]

    try:
        daily_candles = get_klines(
            symbol,
            "1d",
            100
        )

        four_hour_candles = get_klines(
            symbol,
            "4h",
            100
        )

        weekly_candles = get_klines(
            symbol,
            "1w",
            100
        )

        daily = analyze_timeframe(
            daily_candles
        )

        four_hour = analyze_timeframe(
            four_hour_candles
        )

        weekly = analyze_timeframe(
            weekly_candles
        )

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

    except Exception as exc:
        print(
            "Sembol analiz hatası:",
            symbol,
            repr(exc)
        )
        return None


# =========================================================
# PERFORMANS ANALIZI
# =========================================================

def get_trade_pnl(trade):
    """
    Yeni kayıtlarda pnl_try kullanılır.
    Eski sürümlerde farklı isimle tutulmuş olabilecek
    sonuç alanları da kontrol edilir.

    Sonuç alanı bulunmuyorsa işlem sıfır kârlı sayılmaz;
    okunamayan kayıt olarak ayrılır.
    """

    possible_fields = [
        "pnl_try",
        "profit_try",
        "realized_pnl",
        "pnl_tl",
        "result_try",
        "net_pnl",
        "profit",
        "pnl"
    ]

    for field in possible_fields:
        if field not in trade:
            continue

        value = trade.get(field)

        if value is None:
            continue

        try:
            result = float(value)

            if math.isfinite(result):
                return result

        except (TypeError, ValueError):
            continue

    return None


def calculate_performance(state):
    trades = state.get("trades", [])

    wins = []
    losses = []
    breakeven = []
    unclassified = []

    for trade in trades:
        pnl = get_trade_pnl(trade)

        if pnl is None:
            unclassified.append(trade)

        elif pnl > 0:
            wins.append(pnl)

        elif pnl < 0:
            losses.append(pnl)

        else:
            breakeven.append(pnl)

    total_profit = sum(wins)
    total_loss = abs(sum(losses))

    classified_count = (
        len(wins)
        + len(losses)
        + len(breakeven)
    )

    win_rate = (
        len(wins) / classified_count * 100
        if classified_count > 0
        else 0
    )

    if total_loss > 0:
        profit_factor = total_profit / total_loss

    elif total_profit > 0:
        profit_factor = 999

    else:
        profit_factor = 0

    total_result = (
        total_profit - total_loss
    )

    expectancy = (
        total_result / classified_count
        if classified_count > 0
        else 0
    )

    return {
        "closed": len(trades),
        "classified": classified_count,
        "unclassified": len(unclassified),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(breakeven),
        "win_rate": round(win_rate, 1),
        "profit_factor": round(profit_factor, 3),
        "expectancy": round(expectancy, 4),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "total_result": round(total_result, 4)
    }


def rejection_statistics(results):
    counts = {}

    for result in results:
        for reason in result.get("rejections", []):
            counts[reason] = (
                counts.get(reason, 0) + 1
            )

    return counts


# =========================================================
# TELEGRAM RAPORU
# =========================================================

def build_report(
    state,
    results,
    prices,
    usdt_try,
    scanned_count=None
):
    approved = [
        r for r in results
        if r and r.get("approved")
    ]

    analyzed = [
        r for r in results
        if r
    ]

    approved.sort(
        key=lambda x: x["combined_score"],
        reverse=True
    )

    performance = calculate_performance(state)
    shadow = shadow_performance(state)

    value = portfolio_value(
        state,
        prices,
        usdt_try
    )

    initial = safe_float(
        state.get("initial_cash"),
        STARTING_CASH
    )

    total_pnl = value - initial

    if scanned_count is None:
        scanned_count = len(results)

    lines = [
        "MASA TARAYICI " + VERSION,
        "Saat: " + now_utc().strftime(
            "%Y-%m-%d %H:%M UTC"
        ),
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "--------------------------------",
        "Taranan: " + str(scanned_count),
        "Analiz edilen: " + str(len(analyzed)),
        "Birleşik AL adayı: " + str(len(approved)),
        "Açık sanal pozisyon: " + str(
            len(state["positions"])
        ),
        "--------------------------------",
        "SANAL PORTFOY",
        "Başlangıç: %.2f TL" % initial,
        "Nakit: %.2f TL" % safe_float(
            state.get("cash")
        ),
        "Toplam değer: %.2f TL" % value,
        "Toplam sonuç: %+.2f TL" % total_pnl,
        "--------------------------------",
        "ISLEM PERFORMANSI",
        "Kapanan kayıt: " + str(
            performance["closed"]
        ),
        "Sonucu okunabilen: " + str(
            performance["classified"]
        ),
        "Sonucu okunamayan: " + str(
            performance["unclassified"]
        ),
        "Kâr / Zarar / Başabaş: %s / %s / %s" % (
            performance["wins"],
            performance["losses"],
            performance["breakeven"]
        ),
        "Başarı oranı: %%%s" % (
            performance["win_rate"]
        ),
        "Kâr faktörü: " + str(
            performance["profit_factor"]
        ),
        "İşlem başına sonuç: %.4f TL" % (
            performance["expectancy"]
        ),
        "--------------------------------",
        "GOLGE SINYAL TAKIBI"
    ]

    for horizon in SHADOW_HORIZONS:
        item = shadow[str(horizon)]

        lines.append(
            "%s saat: %s ölçüm | Bekleyen: %s | Başarı %%%s | Ortalama %s%%"
            % (
                horizon,
                item["count"],
                item["pending"],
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
                + " | Net O/R: %.2f" % (
                    item["levels"]["net_rr"]
                )
                + " | RSI: %.1f" % (
                    item["four_hour"]["rsi"]
                )
            )

    else:
        lines.append(
            "Bu taramada birleşik AL sinyali yok."
        )

    lines.append("--------------------------------")
    lines.append("EN ÇOK RED NEDENLERİ")

    rejection_counts = rejection_statistics(
        analyzed
    )

    sorted_rejections = sorted(
        rejection_counts.items(),
        key=lambda x: x[1],
        reverse=True
    )

    if sorted_rejections:
        for reason, count in sorted_rejections[:5]:
            lines.append(
                reason + ": " + str(count)
            )
    else:
        lines.append("Red kaydı yok.")

    lines.append("--------------------------------")

    return "\n".join(lines)


# =========================================================
# ANA TARAMA
# =========================================================

def main():
    print(
        "Masa Tarayıcı",
        VERSION,
        "başlıyor."
    )

    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik kilidi: Gerçek emirler kapalı olmalıdır."
        )

    state = load_state()

    try:
        symbols = get_exchange_symbols()
        prices = get_ticker_prices()
        usdt_try = get_usdt_try(prices)

        if usdt_try <= 0:
            raise RuntimeError(
                "USDTTRY kuru alınamadı. "
                "Portföy işlemleri durduruldu."
            )

        symbols = [
            item for item in symbols
            if item["symbol"] in prices
        ]

        ticker_data = api_get(
            "/api/v3/ticker/24hr"
        )

        volumes = {
            item["symbol"]: safe_float(
                item.get("quoteVolume")
            )
            for item in ticker_data
        }

        symbols.sort(
            key=lambda item: volumes.get(
                item["symbol"],
                0
            ),
            reverse=True
        )

        symbols = symbols[:MAX_SYMBOLS]
        scanned_count = len(symbols)

        # Önce mevcut pozisyonları kontrol et.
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
                executor.submit(
                    analyze_symbol,
                    item
                )
                for item in symbols
            ]

            for future in concurrent.futures.as_completed(
                futures
            ):
                try:
                    result = future.result()

                    if result:
                        results.append(result)

                except Exception as exc:
                    print(
                        "Analiz görevi hatası:",
                        repr(exc)
                    )

        # Önce eski gölge sinyallerini güncelle.
        update_shadow_signals(
            state,
            prices
        )

        # Yeni onaylanan sinyalleri gölge takibine ekle.
        for result in results:
            if result.get("approved"):
                add_shadow_signal(
                    state,
                    result
                )

        approved = [
            r for r in results
            if r.get("approved")
        ]

        approved.sort(
            key=lambda x: x["combined_score"],
            reverse=True
        )

        # Her taramada en fazla bir yeni sanal pozisyon.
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
                    + "\nNet ödül/risk: %.2f" % (
                        candidate["levels"]["net_rr"]
                    )
                    + "\nSanal portföyde işlem açıldı."
                )

                break

        report = build_report(
            state,
            results,
            prices,
            usdt_try,
            scanned_count
        )

        print(report)

        telegram_send(report)

        state["performance"] = calculate_performance(
            state
        )

        save_state(state)

        print(
            "Tarama tamamlandı."
        )

    except Exception as exc:
        print(
            "Tarama hatası:",
            repr(exc)
        )

        try:
            save_state(state)

        except Exception as save_exc:
            print(
                "Portföy kaydedilemedi:",
                repr(save_exc)
            )

        telegram_send(
            "MASA TARAYICI " + VERSION
            + "\nTarama hatası oluştu.\n"
            + str(exc)[:500]
        )


if __name__ == "__main__":
    main()
