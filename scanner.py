import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

# =========================================================
# MASA TARAYICI 8.3
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# ADAPTIF HAFTALIK VERI | MUHASEBE DENETIMI
# 24 SAATLIK GOLGE PERFORMANS TAKIBI
# GERCEK EMIRLER KAPALI
# =========================================================

VERSION = "8.3"
REAL_ORDERS_ENABLED = False

API_BASES = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
]

STATE_FILE = "paper_state.json"

STARTING_CASH = 100.0
MAX_SYMBOLS = 120
MAX_POSITIONS = 5
MAX_POSITION_CASH_PERCENT = 0.20
MIN_TRADE_CASH = 5.0

FEE_RATE = 0.001
SLIPPAGE = 0.0005
ROUND_TRIP_COST_PERCENT = (FEE_RATE * 2 + SLIPPAGE * 2) * 100

DAILY_WEIGHT = 0.30
FOUR_HOUR_WEIGHT = 0.50
WEEKLY_WEIGHT = 0.20

MIN_DAILY_SCORE = 50
MIN_4H_SCORE = 58
MIN_WEEKLY_SCORE = 25
MIN_COMBINED_SCORE = 72

MIN_VOLUME_RATIO = 0.90
RSI_MIN = 44
RSI_MAX = 68

MAX_DAILY_ATR_PERCENT = 7.5
MAX_4H_ATR_PERCENT = 4.5

STOP_ATR_MULTIPLIER = 1.5
TARGET_ATR_MULTIPLIER = 2.5
MIN_NET_REWARD_RISK = 1.20

DAILY_MIN_CANDLES = 60
FOUR_HOUR_MIN_CANDLES = 60
WEEKLY_MIN_CANDLES = 20

SHADOW_HORIZONS = (4, 12, 24)
SHADOW_MAX_RECORDS = 1500
SHADOW_COOLDOWN_HOURS = 4
ALERT_COOLDOWN_HOURS = 6
SHADOW_LATE_WARNING_MINUTES = 30

MAX_WORKERS = 8
REQUEST_TIMEOUT = 15

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD", "USDP",
    "DAI", "USDE", "USDS", "PYUSD", "EURC", "USTC",
    "BFUSD", "USDD", "FRAX", "LUSD", "GUSD", "RLUSD",
    "USD1", "XUSD"
}

LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

ACTIVE_API_BASE = None


# =========================================================
# GENEL YARDIMCILAR
# =========================================================

def utc_now():
    return datetime.now(timezone.utc)


def iso_now():
    return utc_now().isoformat()


def parse_time(value):
    if not value:
        return None

    try:
        result = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result

    except Exception:
        return None


def number(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except Exception:
        return default


def money(value):
    return f"{number(value):.2f} TL"


def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message[:4000],
        "disable_web_page_preview": "true"
    }).encode()

    try:
        request = urllib.request.Request(url, data=payload)

        with urllib.request.urlopen(
            request,
            timeout=REQUEST_TIMEOUT
        ) as response:
            return response.status == 200

    except Exception as error:
        print("Telegram hatasi:", error)
        return False


# =========================================================
# BINANCE API
# =========================================================

def api_get(path, params=None):
    global ACTIVE_API_BASE

    query = urllib.parse.urlencode(params or {})
    suffix = "?" + query if query else ""

    bases = []

    if ACTIVE_API_BASE:
        bases.append(ACTIVE_API_BASE)

    bases.extend(
        base for base in API_BASES
        if base not in bases
    )

    errors = []

    for base in bases:
        url = base + path + suffix

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "MasaTarayici/8.3",
                "Accept": "application/json"
            }
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT
            ) as response:

                result = json.loads(
                    response.read().decode("utf-8")
                )

                ACTIVE_API_BASE = base
                return result

        except Exception as error:
            errors.append(
                f"{base}: {type(error).__name__}: {error}"
            )

    raise RuntimeError(
        "Binance API yanit vermedi. "
        + " | ".join(errors)
    )


def get_ticker_price(symbol):
    result = api_get(
        "/api/v3/ticker/price",
        {"symbol": symbol}
    )

    return number(result.get("price"))


def get_quote_to_tl_rate(quote):
    if quote == "TRY":
        return 1.0

    if quote == "USDT":
        return get_ticker_price("USDTTRY")

    return 0.0


def symbol_quote(symbol):
    if symbol.endswith("USDT"):
        return "USDT"

    if symbol.endswith("TRY"):
        return "TRY"

    return ""


def get_exchange_symbols():
    info = api_get("/api/v3/exchangeInfo")
    tickers = api_get("/api/v3/ticker/24hr")

    eligible = {}

    for item in info.get("symbols", []):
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

        if any(
            symbol.endswith(suffix)
            for suffix in LEVERAGED_SUFFIXES
        ):
            continue

        eligible[symbol] = quote

    usdt_try_rate = 0.0

    try:
        usdt_try_rate = get_ticker_price("USDTTRY")
    except Exception:
        pass

    ranked = []

    for ticker in tickers:
        symbol = ticker.get("symbol", "")
        quote = eligible.get(symbol)

        if not quote:
            continue

        quote_volume = number(ticker.get("quoteVolume"))

        if quote == "TRY":
            volume_tl = quote_volume
        else:
            volume_tl = quote_volume * usdt_try_rate

        if volume_tl > 0:
            ranked.append((volume_tl, symbol))

    ranked.sort(reverse=True)

    return [
        symbol
        for _, symbol in ranked[:MAX_SYMBOLS]
    ]


def get_klines(symbol, interval, limit=120):
    return api_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit
        }
    )


def remove_unclosed_candle(rows):
    now_ms = int(utc_now().timestamp() * 1000)

    closed = []

    for row in rows:
        try:
            close_time = int(row[6])

            if close_time < now_ms:
                closed.append(row)

        except Exception:
            continue

    return closed


# =========================================================
# TEKNIK GOSTERGELER
# =========================================================

def calculate_ema(values, period):
    if not values:
        return []

    multiplier = 2 / (period + 1)
    result = [values[0]]

    for value in values[1:]:
        result.append(
            value * multiplier
            + result[-1] * (1 - multiplier)
        )

    return result


def calculate_rsi(closes, period=14):
    if len(closes) <= period:
        return 50.0

    changes = [
        closes[i] - closes[i - 1]
        for i in range(1, len(closes))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss

    return 100 - (100 / (1 + rs))


def calculate_atr(rows, period=14):
    if len(rows) < period + 1:
        return 0.0

    ranges = []

    for i in range(1, len(rows)):
        high = number(rows[i][2])
        low = number(rows[i][3])
        previous = number(rows[i - 1][4])

        ranges.append(max(
            high - low,
            abs(high - previous),
            abs(low - previous)
        ))

    selected = ranges[-period:]

    return (
        sum(selected) / len(selected)
        if selected else 0.0
    )


def calculate_timeframe_score(rows, timeframe):
    minimum = (
        WEEKLY_MIN_CANDLES
        if timeframe == "1w"
        else DAILY_MIN_CANDLES
        if timeframe == "1d"
        else FOUR_HOUR_MIN_CANDLES
    )

    if len(rows) < minimum:
        raise ValueError(
            f"{timeframe} yetersiz mum: "
            f"{len(rows)}/{minimum}"
        )

    closes = [number(row[4]) for row in rows]
    volumes = [number(row[5]) for row in rows]

    current = closes[-1]

    ema20 = calculate_ema(closes, 20)
    ema50 = calculate_ema(closes, 50)

    momentum_period = min(10, len(closes) - 1)

    base = closes[-momentum_period - 1]

    momentum = (
        (current / base - 1) * 100
        if base > 0 else 0.0
    )

    rsi = calculate_rsi(closes)

    volume_period = min(20, len(volumes) - 1)

    average_volume = (
        sum(volumes[-volume_period - 1:-1])
        / volume_period
        if volume_period > 0 else 0.0
    )

    volume_ratio = (
        volumes[-1] / average_volume
        if average_volume > 0 else 0.0
    )

    score = 50.0

    score += 10 if current > ema20[-1] else -8
    score += 12 if ema20[-1] > ema50[-1] else -8

    score += max(
        -12,
        min(12, momentum * 2)
    )

    if 48 <= rsi <= 65:
        score += 10
    elif rsi > 72 or rsi < 35:
        score -= 10

    if volume_ratio >= 1.2:
        score += 8
    elif volume_ratio < 0.7:
        score -= 8

    return {
        "score": max(0.0, min(100.0, score)),
        "rsi": rsi,
        "volume_ratio": volume_ratio,
        "atr": calculate_atr(rows),
        "price": current,
        "candle_count": len(rows),
        "ema20": ema20[-1],
        "ema50": ema50[-1],
        "momentum": momentum
    }


# =========================================================
# VARLIK ANALIZI
# =========================================================

def analyze_symbol(symbol):
    daily_raw = get_klines(symbol, "1d", 100)
    four_hour_raw = get_klines(symbol, "4h", 100)
    weekly_raw = get_klines(symbol, "1w", 100)

    daily = remove_unclosed_candle(daily_raw)
    four_hour = remove_unclosed_candle(four_hour_raw)
    weekly = remove_unclosed_candle(weekly_raw)

    d = calculate_timeframe_score(daily, "1d")
    h = calculate_timeframe_score(four_hour, "4h")

    weekly_ok = len(weekly) >= WEEKLY_MIN_CANDLES
    weekly_reason = ""

    if weekly_ok:
        w = calculate_timeframe_score(weekly, "1w")

        combined = (
            d["score"] * DAILY_WEIGHT
            + h["score"] * FOUR_HOUR_WEIGHT
            + w["score"] * WEEKLY_WEIGHT
        )

        weekly_score = w["score"]

    else:
        w = None

        # Haftalik veri yoksa kalan agirliklar yeniden dagitilir.
        daily_adaptive_weight = (
            DAILY_WEIGHT / (DAILY_WEIGHT + FOUR_HOUR_WEIGHT)
        )

        four_hour_adaptive_weight = (
            FOUR_HOUR_WEIGHT / (DAILY_WEIGHT + FOUR_HOUR_WEIGHT)
        )

        combined = (
            d["score"] * daily_adaptive_weight
            + h["score"] * four_hour_adaptive_weight
        )

        weekly_score = None
        weekly_reason = (
            f"Haftalik veri yetersiz: "
            f"{len(weekly)}/{WEEKLY_MIN_CANDLES}"
        )

    price = h["price"]

    if price <= 0:
        raise ValueError("Gecersiz fiyat")

    daily_atr_percent = d["atr"] / price * 100
    four_hour_atr_percent = h["atr"] / price * 100

    reasons = []

    if d["score"] < MIN_DAILY_SCORE:
        reasons.append("Günlük puan yetersiz")

    if h["score"] < MIN_4H_SCORE:
        reasons.append("4 saatlik puan yetersiz")

    if weekly_ok and weekly_score < MIN_WEEKLY_SCORE:
        reasons.append("Haftalık puan yetersiz")

    if combined < MIN_COMBINED_SCORE:
        reasons.append("Birleşik puan yetersiz")

    if h["volume_ratio"] < MIN_VOLUME_RATIO:
        reasons.append("Hacim filtresi")

    if not RSI_MIN <= h["rsi"] <= RSI_MAX:
        reasons.append("RSI filtresi")

    if daily_atr_percent > MAX_DAILY_ATR_PERCENT:
        reasons.append("Günlük oynaklık sınırı")

    if four_hour_atr_percent > MAX_4H_ATR_PERCENT:
        reasons.append("4 saatlik oynaklık sınırı")

    stop_distance = h["atr"] * STOP_ATR_MULTIPLIER
    target_distance = h["atr"] * TARGET_ATR_MULTIPLIER

    costs = price * (
        FEE_RATE * 2 + SLIPPAGE * 2
    )

    net_reward = target_distance - costs
    net_risk = stop_distance + costs

    reward_risk = (
        net_reward / net_risk
        if net_risk > 0 else 0
    )

    if reward_risk < MIN_NET_REWARD_RISK:
        reasons.append("Net ödül/risk yetersiz")

    return {
        "symbol": symbol,
        "price": price,
        "score": round(combined, 2),
        "daily_score": round(d["score"], 2),
        "four_hour_score": round(h["score"], 2),
        "weekly_score": (
            round(weekly_score, 2)
            if weekly_score is not None else None
        ),
        "weekly_ok": weekly_ok,
        "weekly_count": len(weekly),
        "weekly_reason": weekly_reason,
        "rsi": round(h["rsi"], 2),
        "volume_ratio": round(h["volume_ratio"], 3),
        "daily_atr_percent": round(daily_atr_percent, 3),
        "four_hour_atr_percent": round(four_hour_atr_percent, 3),
        "atr": h["atr"],
        "reward_risk": round(reward_risk, 3),
        "approved": not reasons,
        "reasons": reasons
    }


def analyze_symbol_safe(symbol):
    try:
        return {
            "ok": True,
            "symbol": symbol,
            "result": analyze_symbol(symbol)
        }

    except Exception as error:
        return {
            "ok": False,
            "symbol": symbol,
            "error": (
                f"{type(error).__name__}: {error}"
            )[:180]
        }


# =========================================================
# DURUM DOSYASI
# =========================================================

def default_state():
    return {
        "version": VERSION,
        "initial_balance": STARTING_CASH,
        "initial_cash": STARTING_CASH,
        "cash": STARTING_CASH,
        "positions": [],
        "trades": [],
        "history": [],
        "cooldowns": {},
        "last_alerts": {},
        "shadow_active": [],
        "shadow_history": [],
        "shadow_snapshots": [],
        "daily_date": "",
        "daily_start_equity": STARTING_CASH,
        "scan_count": 0,
        "performance": {},
        "accounting_ledger": [],
        "accounting_baseline": None,
        "legacy_accounting_difference": None
    }


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)

    if not isinstance(state, dict):
        raise RuntimeError(
            "paper_state.json gecerli bir sozluk degil."
        )

    defaults = default_state()

    for key, value in defaults.items():
        if key not in state or state[key] is None:
            state[key] = value

    list_fields = (
        "positions",
        "trades",
        "history",
        "shadow_active",
        "shadow_history",
        "shadow_snapshots",
        "accounting_ledger"
    )

    for key in list_fields:
        if not isinstance(state.get(key), list):
            state[key] = []

    dict_fields = (
        "cooldowns",
        "last_alerts",
        "performance"
    )

    for key in dict_fields:
        if not isinstance(state.get(key), dict):
            state[key] = {}

    state["initial_cash"] = number(
        state.get("initial_cash"),
        number(state.get("initial_balance"), STARTING_CASH)
    )

    state["initial_balance"] = number(
        state.get("initial_balance"),
        state["initial_cash"]
    )

    state["cash"] = number(
        state.get("cash"),
        state["initial_cash"]
    )

    # Eski pozisyon alanlarini koruyarak uyumlu hale getir.
    for position in state["positions"]:
        position.setdefault(
            "entry_price",
            position.get("entry", 0)
        )

        position.setdefault(
            "cost_tl",
            position.get("cost", 0)
        )

        position.setdefault(
            "quote_asset",
            symbol_quote(position.get("symbol", ""))
        )

        position.setdefault(
            "last_price",
            position.get("entry_price", 0)
        )

        position.setdefault(
            "peak_price",
            position.get("entry_price", 0)
        )

    state["version"] = VERSION

    return state


def save_state(state):
    state["version"] = VERSION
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
# MUHASEBE DENETIMI
# =========================================================

def add_ledger_entry(state, event, amount, symbol=""):
    state.setdefault("accounting_ledger", [])

    state["accounting_ledger"].append({
        "time": iso_now(),
        "event": event,
        "symbol": symbol,
        "cash_change": number(amount)
    })


def calculate_performance(state):
    trades = state.get("trades", [])

    wins = []
    losses = []
    breakeven = 0
    unclassified = 0

    for trade in trades:
        pnl = trade.get("pnl_tl")

        if pnl is None:
            pnl = trade.get("pnl")

        if pnl is None:
            unclassified += 1
            continue

        pnl = number(pnl)

        if pnl > 0.000001:
            wins.append(pnl)

        elif pnl < -0.000001:
            losses.append(abs(pnl))

        else:
            breakeven += 1

    total_profit = sum(wins)
    total_loss = sum(losses)
    total_result = total_profit - total_loss

    classified = len(wins) + len(losses) + breakeven

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else 999.0 if total_profit > 0 else 0.0
    )

    result = {
        "closed": len(trades),
        "classified": classified,
        "unclassified": unclassified,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": breakeven,
        "win_rate": (
            len(wins) / classified * 100
            if classified else 0
        ),
        "profit_factor": profit_factor,
        "expectancy": (
            total_result / classified
            if classified else 0
        ),
        "total_profit": total_profit,
        "total_loss": total_loss,
        "total_result": total_result
    }

    state["performance"] = result

    return result


def initialize_accounting_audit(state):
    if state.get("accounting_baseline") is not None:
        baseline = state["accounting_baseline"]

        if "ledger_start_index" not in baseline:
            baseline["ledger_start_index"] = len(
                state.get("accounting_ledger", [])
            )

        return

    performance = calculate_performance(state)

    initial = number(
        state.get("initial_cash"),
        STARTING_CASH
    )

    cash = number(state.get("cash"))

    open_value = 0.0

    for position in state.get("positions", []):
        price = number(
            position.get("last_price"),
            number(position.get("entry_price"))
        )

        quantity = number(position.get("quantity"))

        quote = (
            position.get("quote_asset")
            or symbol_quote(position.get("symbol", ""))
        )

        try:
            rate = get_quote_to_tl_rate(quote)
        except Exception:
            rate = 0.0

        open_value += quantity * price * rate

    portfolio_result = cash + open_value - initial

    if state.get("legacy_accounting_difference") is None:
        state["legacy_accounting_difference"] = round(
            portfolio_result - performance["total_result"],
            8
        )

    state["accounting_baseline"] = {
        "created": iso_now(),
        "cash": cash,
        "closed_trade_count": len(state.get("trades", [])),
        "closed_trade_result": performance["total_result"],
        "ledger_start_index": len(
            state.get("accounting_ledger", [])
        )
    }


def calculate_ledger_check(state):
    baseline = state.get("accounting_baseline")

    if not isinstance(baseline, dict):
        return None

    expected_cash = number(baseline.get("cash"))

    start_index = int(
        number(baseline.get("ledger_start_index"))
    )

    ledger = state.get("accounting_ledger", [])

    for entry in ledger[start_index:]:
        expected_cash += number(
            entry.get("cash_change")
        )

    return number(state.get("cash")) - expected_cash


# =========================================================
# SANAL ISLEMLER
# =========================================================

def open_paper_position(state, analysis):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gercek emirler bu surumde kapali."
        )

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    symbol = analysis["symbol"]

    if any(
        p.get("symbol") == symbol
        for p in state["positions"]
    ):
        return False

    quote = symbol_quote(symbol)

    rate = get_quote_to_tl_rate(quote)

    if rate <= 0:
        return False

    cash = number(state.get("cash"))

    allocation = min(
        cash,
        number(state.get("initial_cash"))
        * MAX_POSITION_CASH_PERCENT
    )

    if allocation < MIN_TRADE_CASH:
        return False

    entry_price = analysis["price"] * (1 + SLIPPAGE)

    quantity_quote = allocation / rate
    quantity = quantity_quote / entry_price

    entry_fee_quote = quantity_quote * FEE_RATE

    total_cost_tl = (
        quantity_quote + entry_fee_quote
    ) * rate

    if total_cost_tl > cash:
        return False

    state["cash"] = cash - total_cost_tl

    add_ledger_entry(
        state,
        "OPEN",
        -total_cost_tl,
        symbol
    )

    atr = number(analysis["atr"])

    state["positions"].append({
        "symbol": symbol,
        "entry": entry_price,
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": total_cost_tl,
        "cost_tl": total_cost_tl,
        "entry_fee": entry_fee_quote * rate,
        "stop": entry_price - atr * STOP_ATR_MULTIPLIER,
        "target": entry_price + atr * TARGET_ATR_MULTIPLIER,
        "peak_price": entry_price,
        "last_price": entry_price,
        "opened": iso_now(),
        "entry_score": analysis["score"],
        "quote_asset": quote
    })

    return True


def close_paper_position(state, position, exit_price, reason):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gercek emirler bu surumde kapali."
        )

    symbol = position["symbol"]

    quote = (
        position.get("quote_asset")
        or symbol_quote(symbol)
    )

    rate = get_quote_to_tl_rate(quote)

    if rate <= 0:
        return False

    quantity = number(position.get("quantity"))

    entry_price = number(
        position.get("entry_price", position.get("entry"))
    )

    executed_exit = exit_price * (1 - SLIPPAGE)

    gross_proceeds = quantity * executed_exit
    exit_fee = gross_proceeds * FEE_RATE

    net_proceeds_tl = (
        gross_proceeds - exit_fee
    ) * rate

    entry_cost_tl = number(
        position.get("cost_tl", position.get("cost"))
    )

    pnl_tl = net_proceeds_tl - entry_cost_tl

    state["cash"] = (
        number(state.get("cash"))
        + net_proceeds_tl
    )

    add_ledger_entry(
        state,
        "CLOSE",
        net_proceeds_tl,
        symbol
    )

    trade = {
        "symbol": symbol,
        "entry_price": entry_price,
        "exit_price": executed_exit,
        "quantity": quantity,
        "entry_cost_tl": entry_cost_tl,
        "exit_value_tl": net_proceeds_tl,
        "entry_fee_tl": number(
            position.get("entry_fee")
        ),
        "exit_fee_tl": exit_fee * rate,
        "pnl_tl": pnl_tl,
        "pnl": pnl_tl,
        "reason": reason,
        "opened": position.get("opened"),
        "closed": iso_now()
    }

    state["trades"].append(trade)
    state["history"].append(trade.copy())

    state["positions"] = [
        p for p in state["positions"]
        if p.get("symbol") != symbol
    ]

    return True


def manage_positions(state):
    for position in list(state["positions"]):
        try:
            price = get_ticker_price(position["symbol"])
        except Exception as error:
            print(
                "Pozisyon fiyat hatasi:",
                position.get("symbol"),
                error
            )
            continue

        if price <= 0:
            continue

        position["last_price"] = price

        position["peak_price"] = max(
            number(position.get("peak_price")),
            price
        )

        if price <= number(position.get("stop")):
            close_paper_position(
                state,
                position,
                price,
                "STOP"
            )

        elif price >= number(position.get("target")):
            close_paper_position(
                state,
                position,
                price,
                "HEDEF"
            )


def calculate_equity(state):
    total = number(state.get("cash"))

    for position in state.get("positions", []):
        symbol = position.get("symbol")
        quantity = number(position.get("quantity"))

        quote = (
            position.get("quote_asset")
            or symbol_quote(symbol)
        )

        try:
            price = get_ticker_price(symbol)
            position["last_price"] = price
        except Exception:
            price = number(position.get("last_price"))

        try:
            rate = get_quote_to_tl_rate(quote)
        except Exception:
            rate = 0.0

        total += quantity * price * rate

    return total


# =========================================================
# GOLGE SINYAL TAKIBI
# =========================================================

def create_shadow_record(state, analysis):
    now = utc_now()
    symbol = analysis["symbol"]

    for record in state["shadow_active"]:
        if record.get("symbol") != symbol:
            continue

        created = parse_time(record.get("created"))

        if created and now - created < timedelta(
            hours=SHADOW_COOLDOWN_HOURS
        ):
            return

    state["shadow_active"].append({
        "symbol": symbol,
        "created": now.isoformat(),
        "entry_price": analysis["price"],
        "score": analysis["score"],
        "daily_score": analysis["daily_score"],
        "four_hour_score": analysis["four_hour_score"],
        "weekly_score": analysis["weekly_score"],
        "weekly_ok": analysis["weekly_ok"],
        "daily_atr_percent": analysis["daily_atr_percent"],
        "four_hour_atr_percent": analysis["four_hour_atr_percent"],
        "volume_ratio": analysis["volume_ratio"],
        "snapshots": {},
        "completed": None,
        "schema_version": 3,
        "cohort_version": VERSION
    })


def get_historical_price_at(symbol, target_time):
    target_ms = int(target_time.timestamp() * 1000)

    rows = api_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": "1m",
            "startTime": max(0, target_ms - 60000),
            "limit": 3
        }
    )

    if not rows:
        return None

    candidates = []

    for row in rows:
        try:
            open_ms = int(row[0])
            close_ms = int(row[6])

            if close_ms < target_ms:
                candidates.append((open_ms, row))

        except Exception:
            continue

    if not candidates:
        return None

    _, selected = max(
        candidates,
        key=lambda item: item[0]
    )

    return {
        "price": number(selected[4]),
        "candle_time": datetime.fromtimestamp(
            number(selected[6]) / 1000,
            tz=timezone.utc
        )
    }


def update_shadow_history(state):
    now = utc_now()
    remaining = []

    for record in state["shadow_active"]:
        created = parse_time(record.get("created"))
        entry = number(record.get("entry_price"))
        symbol = record.get("symbol")

        if not created or entry <= 0 or not symbol:
            continue

        snapshots = record.setdefault("snapshots", {})

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)

            if key in snapshots:
                continue

            target_time = created + timedelta(hours=horizon)

            if now < target_time:
                continue

            try:
                historical = get_historical_price_at(
                    symbol,
                    target_time
                )

                if historical:
                    price = historical["price"]
                    measured_at = historical["candle_time"]
                    source = "1m_historical"

                else:
                    # Tarihsel veri bulunamazsa mevcut fiyat kullanilir.
                    price = get_ticker_price(symbol)
                    measured_at = now
                    source = "current_fallback"

            except Exception as error:
                print(
                    "Golge olcum bekliyor:",
                    symbol,
                    horizon,
                    error
                )
                continue

            if price <= 0:
                continue

            gross_change = (price / entry - 1) * 100

            net_change = (
                (1 + gross_change / 100)
                * (
                    1
                    - (
                        FEE_RATE * 2
                        + SLIPPAGE * 2
                    )
                )
                - 1
            ) * 100

            elapsed = (
                measured_at - created
            ).total_seconds() / 3600

            delay_minutes = max(
                0,
                (
                    measured_at - target_time
                ).total_seconds() / 60
            )

            snapshots[key] = {
                "price": price,
                "change_percent": gross_change,
                "net_change_percent": net_change,
                "recorded": now.isoformat(),
                "measured_at": measured_at.isoformat(),
                "actual_elapsed_hours": elapsed,
                "delay_minutes": delay_minutes,
                "late": (
                    delay_minutes
                    > SHADOW_LATE_WARNING_MINUTES
                ),
                "source": source
            }

        if all(
            str(h) in snapshots
            for h in SHADOW_HORIZONS
        ):
            record["completed"] = now.isoformat()

            record["completion_reason"] = (
                "24_SAAT_OLCUM_TAMAMLANDI"
            )

            state["shadow_history"].append(record)

        else:
            remaining.append(record)

    state["shadow_active"] = remaining

    state["shadow_history"] = (
        state["shadow_history"][-SHADOW_MAX_RECORDS:]
    )


def get_shadow_statistics(records, horizon):
    key = str(horizon)

    measured = []
    pending = 0
    late_count = 0
    elapsed_values = []
    delay_values = []
    historical_count = 0
    fallback_count = 0

    for record in records:
        snapshots = record.get("snapshots", {})

        snapshot = (
            snapshots.get(key)
            if isinstance(snapshots, dict)
            else None
        )

        if isinstance(snapshot, dict):
            value = snapshot.get("net_change_percent")

            if value is None:
                gross = number(
                    snapshot.get("change_percent")
                )

                value = (
                    (1 + gross / 100)
                    * (
                        1
                        - (
                            FEE_RATE * 2
                            + SLIPPAGE * 2
                        )
                    )
                    - 1
                ) * 100

            measured.append(number(value))

            elapsed = number(
                snapshot.get("actual_elapsed_hours")
            )

            delay = number(
                snapshot.get("delay_minutes")
            )

            if elapsed > 0:
                elapsed_values.append(elapsed)

            delay_values.append(delay)

            if snapshot.get("late"):
                late_count += 1

            if snapshot.get("source") == "1m_historical":
                historical_count += 1
            else:
                fallback_count += 1

        else:
            created = parse_time(record.get("created"))

            if created:
                age = (
                    utc_now() - created
                ).total_seconds() / 3600

                if age < horizon:
                    pending += 1

    wins = sum(1 for x in measured if x > 0)

    return {
        "measured": len(measured),
        "pending": pending,
        "wins": wins,
        "losses": sum(
            1 for x in measured if x < 0
        ),
        "win_rate": (
            wins / len(measured) * 100
            if measured else 0
        ),
        "average": (
            sum(measured) / len(measured)
            if measured else 0
        ),
        "average_elapsed": (
            sum(elapsed_values) / len(elapsed_values)
            if elapsed_values else 0
        ),
        "late": late_count,
        "average_delay": (
            sum(delay_values) / len(delay_values)
            if delay_values else 0
        ),
        "historical": historical_count,
        "fallback": fallback_count
    }


# =========================================================
# RAPOR
# =========================================================

def build_report(
    state,
    scanned,
    analyzed,
    approved,
    rejection_counts,
    analysis_errors,
    weekly_missing
):
    performance = calculate_performance(state)

    initial = number(
        state.get("initial_cash"),
        STARTING_CASH
    )

    cash = number(state.get("cash"))
    equity = calculate_equity(state)

    portfolio_result = equity - initial

    legacy_difference = number(
        state.get("legacy_accounting_difference")
    )

    ledger_difference = calculate_ledger_check(state)

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        f"API: {ACTIVE_API_BASE or 'Bilinmiyor'}",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        (
            "Haftalık veri 20 mumun altındaysa "
            "haftalık ağırlık çıkarılır; günlük/4 saatlik "
            "ağırlıklar yeniden ölçeklenir."
        ),
        "--------------------------------",
        f"Taranan: {scanned}",
        f"Analiz edilen: {analyzed}",
        f"Analiz hatası: {sum(analysis_errors.values())}",
        f"Birleşik AL adayı: {approved}",
        f"Açık sanal pozisyon: {len(state['positions'])}",
        "--------------------------------",
        "SANAL PORTFÖY",
        f"Başlangıç: {initial:.2f} TL",
        f"Nakit: {cash:.2f} TL",
        f"Toplam değer: {equity:.2f} TL",
        f"Toplam sonuç: {portfolio_result:+.2f} TL",
        "--------------------------------",
        "İŞLEM PERFORMANSI",
        f"Kapanan kayıt: {performance['closed']}",
        f"Sonucu okunabilen: {performance['classified']}",
        f"Sonucu okunamayan: {performance['unclassified']}",
        (
            f"Kâr / Zarar / Başabaş: "
            f"{performance['wins']} / "
            f"{performance['losses']} / "
            f"{performance['breakeven']}"
        ),
        f"Başarı oranı: %{performance['win_rate']:.1f}",
        f"Kâr faktörü: {performance['profit_factor']:.3f}",
        f"İşlem başına sonuç: {performance['expectancy']:+.4f} TL",
        f"İşlem kayıtlarının net toplamı: {performance['total_result']:+.2f} TL",
        f"Portföy - işlem farkı: {portfolio_result - performance['total_result']:+.2f} TL",
        f"Eski dönem muhasebe farkı: {legacy_difference:+.2f} TL",
        (
            f"Yeni dönem nakit kayıt kontrolü: "
            f"{ledger_difference:+.4f} TL"
            if ledger_difference is not None
            else "Yeni dönem nakit kayıt kontrolü: Başlatılmadı"
        ),
        "--------------------------------",
        "GÖLGE SİNYAL TAKİBİ"
    ]

    records = (
        state.get("shadow_history", [])
        + state.get("shadow_active", [])
    )

    for horizon in SHADOW_HORIZONS:
        stats = get_shadow_statistics(
            records,
            horizon
        )

        lines.append(
            f"{horizon} saat: "
            f"{stats['measured']} ölçüm | "
            f"Bekleyen: {stats['pending']} | "
            f"Başarı %{stats['win_rate']:.1f} | "
            f"Net ortalama {stats['average']:+.2f}% | "
            f"Ort. süre {stats['average_elapsed']:.2f} saat | "
            f"Gecikmeli: {stats['late']} | "
            f"Ort. gecikme: {stats['average_delay']:.1f} dk"
        )

    lines.extend([
        "--------------------------------",
        "HAFTALIK VERİSİ EKSİK SEMBOLLER"
    ])

    if weekly_missing:
        lines.append(
            "Günlük + 4 saatlik ağırlıklarla analiz edildi."
        )

        for symbol, count in weekly_missing[:20]:
            lines.append(
                f"{symbol}: 1w yetersiz mum: "
                f"{count}/{WEEKLY_MIN_CANDLES}"
            )

    else:
        lines.append("Eksik haftalık veri yok.")

    lines.extend([
        "--------------------------------",
        "EN ÇOK RED NEDENLERİ"
    ])

    for reason, count in rejection_counts.most_common(8):
        lines.append(f"{reason}: {count}")

    if analysis_errors:
        lines.extend([
            "--------------------------------",
            "ANALİZ HATALARI"
        ])

        for error, count in analysis_errors.most_common(8):
            lines.append(
                f"{count} sembol: {error[:130]}"
            )

    if approved == 0:
        lines.extend([
            "--------------------------------",
            "Bu taramada birleşik AL sinyali yok."
        ])

    return "\n".join(lines)


# =========================================================
# ANA TARAMA
# =========================================================

def run_scan():
    state = load_state()

    initialize_accounting_audit(state)

    manage_positions(state)
    update_shadow_history(state)

    try:
        symbols = get_exchange_symbols()

    except Exception as error:
        message = (
            f"MASA TARAYICI {VERSION}\n"
            f"Binance bağlantı hatası:\n"
            f"{type(error).__name__}: {error}"
        )

        telegram_send(message)
        save_state(state)
        return

    scanned = len(symbols)

    analyzed = 0
    approved = []

    rejection_counts = Counter()
    analysis_errors = Counter()
    weekly_missing = []

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        results = list(
            executor.map(
                analyze_symbol_safe,
                symbols
            )
        )

    for item in results:
        if not item["ok"]:
            analysis_errors[item["error"]] += 1
            continue

        result = item["result"]
        analyzed += 1

        if not result["weekly_ok"]:
            weekly_missing.append((
                result["symbol"],
                result["weekly_count"]
            ))

        if result["approved"]:
            approved.append(result)
            create_shadow_record(state, result)

        else:
            for reason in result["reasons"]:
                rejection_counts[reason] += 1

    approved.sort(
        key=lambda item: item["score"],
        reverse=True
    )

    for analysis in approved:
        if len(state["positions"]) >= MAX_POSITIONS:
            break

        symbol = analysis["symbol"]

        if any(
            p.get("symbol") == symbol
            for p in state["positions"]
        ):
            continue

        last_alert = parse_time(
            state["last_alerts"].get(symbol)
        )

        if last_alert and utc_now() - last_alert < timedelta(
            hours=ALERT_COOLDOWN_HOURS
        ):
            continue

        if open_paper_position(state, analysis):
            state["last_alerts"][symbol] = iso_now()

            telegram_send(
                f"SANAL ALIM: {symbol}\n"
                f"Birleşik puan: {analysis['score']:.1f}/100\n"
                f"Günlük puan: {analysis['daily_score']:.1f}\n"
                f"4 saatlik puan: {analysis['four_hour_score']:.1f}\n"
                f"Haftalık puan: "
                f"{analysis['weekly_score'] if analysis['weekly_ok'] else 'Veri yok'}\n"
                f"Net ödül/risk: {analysis['reward_risk']:.2f}\n"
                "Komisyon ve kayma hesaba katılmıştır.\n"
                "GERÇEK EMİR: KAPALI"
            )

    state["scan_count"] = int(
        state.get("scan_count", 0)
    ) + 1

    report = build_report(
        state,
        scanned,
        analyzed,
        len(approved),
        rejection_counts,
        analysis_errors,
        weekly_missing
    )

    telegram_send(report)

    print(report)

    save_state(state)


def main():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gerçek emir gönderimi bu sürümde kapalıdır."
        )

    try:
        run_scan()

    except Exception as error:
        message = (
            f"MASA TARAYICI {VERSION}\n"
            f"Tarama hatası: "
            f"{type(error).__name__}: {error}"
        )

        telegram_send(message)
        raise


if __name__ == "__main__":
    main()
