import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

# ============================================================
# MASA TARAYICI 8.4
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# DAYANIKLI PORTFOY VERISI | ADAPTIF HAFTALIK ANALIZ
# GERCEK EMIR GONDERIMI KAPALI
# ============================================================

VERSION = "8.4"
REAL_ORDERS_ENABLED = False

API_BASES = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
]

ACTIVE_API_BASE = None
STATE_FILE = "paper_state.json"

STARTING_CASH = 100.0
MAX_SYMBOLS = 120
MAX_POSITIONS = 5
MAX_POSITION_CASH_PERCENT = 0.20

FEE_RATE = 0.001
SLIPPAGE = 0.0005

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

TRAILING_ACTIVATION_PERCENT = 3.0
TRAILING_DISTANCE_PERCENT = 2.0
BREAK_EVEN_ACTIVATION_PERCENT = 1.2

MAX_DAILY_LOSS_PERCENT = 3.0
ALERT_COOLDOWN_HOURS = 6

SHADOW_HORIZONS = (4, 12, 24)
SHADOW_MAX_RECORDS = 1500
SHADOW_COOLDOWN_HOURS = 4

MAX_WORKERS = 6
API_TIMEOUT = 18
API_RETRIES = 3

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD", "USDP",
    "DAI", "USDE", "USDS", "PYUSD", "EURC", "USTC",
    "BFUSD", "USDD", "FRAX", "LUSD", "GUSD", "RLUSD",
    "USD1", "XUSD"
}

LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()


# ============================================================
# ZAMAN VE SAYI YARDIMCILARI
# ============================================================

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

        if not math.isfinite(result):
            return default

        return result

    except Exception:
        return default


def clamp(value, low, high):
    return max(low, min(high, value))


def symbol_quote(symbol):
    if symbol.endswith("USDT"):
        return "USDT"

    if symbol.endswith("TRY"):
        return "TRY"

    return ""


# ============================================================
# TELEGRAM
# ============================================================

def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_TOKEN}/sendMessage"
    )

    chunks = []

    while message:
        chunks.append(message[:3900])
        message = message[3900:]

    success = True

    for chunk in chunks:
        payload = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk,
            "disable_web_page_preview": "true"
        }).encode()

        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded"
            }
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=20
            ) as response:
                data = json.loads(
                    response.read().decode("utf-8")
                )

                if not data.get("ok"):
                    success = False

        except Exception as error:
            print("Telegram gönderim hatası:", error)
            success = False

    return success


# ============================================================
# BINANCE API
# ============================================================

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

    for attempt in range(API_RETRIES):
        for base in bases:
            url = base + path + suffix

            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": f"MasaTarayici/{VERSION}",
                    "Accept": "application/json"
                }
            )

            try:
                with urllib.request.urlopen(
                    request,
                    timeout=API_TIMEOUT
                ) as response:
                    data = json.loads(
                        response.read().decode("utf-8")
                    )

                    ACTIVE_API_BASE = base
                    return data

            except Exception as error:
                errors.append(
                    f"{base}: {type(error).__name__}"
                )

        time.sleep(1.0 + attempt)

    raise RuntimeError(
        "Binance API bağlantısı kurulamadı: "
        + " | ".join(errors[-8:])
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

        if any(symbol.endswith(x) for x in LEVERAGED_SUFFIXES):
            continue

        eligible[symbol] = quote

    try:
        usdt_try = get_ticker_price("USDTTRY")
    except Exception:
        usdt_try = 0.0

    ranked = []

    for ticker in tickers:
        symbol = ticker.get("symbol", "")
        quote = eligible.get(symbol)

        if not quote:
            continue

        quote_volume = number(ticker.get("quoteVolume"))

        if quote == "USDT":
            volume_tl = quote_volume * usdt_try
        else:
            volume_tl = quote_volume

        if volume_tl > 0:
            ranked.append((volume_tl, symbol))

    ranked.sort(reverse=True)

    return [
        symbol for _, symbol in ranked[:MAX_SYMBOLS]
    ]


def get_klines(symbol, interval, limit=100):
    return api_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit
        }
    )


# ============================================================
# TEKNIK GOSTERGELER
# ============================================================

def calculate_rsi(closes, period=14):
    if len(closes) <= period:
        raise ValueError("RSI için mum verisi yetersiz")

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


def calculate_atr(klines, period=14):
    if len(klines) < period + 1:
        raise ValueError("ATR için mum verisi yetersiz")

    ranges = []

    for i in range(1, len(klines)):
        high = number(klines[i][2])
        low = number(klines[i][3])
        previous = number(klines[i - 1][4])

        ranges.append(max(
            high - low,
            abs(high - previous),
            abs(low - previous)
        ))

    selected = ranges[-period:]

    return sum(selected) / len(selected)


def calculate_timeframe_score(klines, timeframe):
    minimum = 20 if timeframe == "1w" else 60

    if len(klines) < minimum:
        raise ValueError(
            f"{timeframe} yetersiz mum: "
            f"{len(klines)}/{minimum}"
        )

    # Henüz kapanmamış son mum analiz dışı bırakılır.
    closed = klines[:-1]

    if len(closed) < minimum - 1:
        raise ValueError(
            f"{timeframe} kapanmış mum sayısı yetersiz"
        )

    closes = [number(row[4]) for row in closed]
    volumes = [number(row[5]) for row in closed]

    current = closes[-1]

    short_period = min(20, len(closes))
    long_period = min(50, len(closes))

    ema20 = sum(closes[-short_period:]) / short_period
    ema50 = sum(closes[-long_period:]) / long_period

    momentum_period = min(10, len(closes) - 1)

    if momentum_period < 2:
        raise ValueError("Momentum verisi yetersiz")

    base_price = closes[-momentum_period - 1]

    momentum = (
        (current / base_price - 1) * 100
        if base_price > 0 else 0
    )

    rsi = calculate_rsi(closes)

    volume_period = min(20, len(volumes) - 1)

    average_volume = (
        sum(volumes[-volume_period - 1:-1]) / volume_period
        if volume_period > 0 else 0
    )

    volume_ratio = (
        volumes[-1] / average_volume
        if average_volume > 0 else 0
    )

    atr = calculate_atr(closed)

    score = 50.0

    score += 10 if current > ema20 else -8
    score += 12 if ema20 > ema50 else -8
    score += clamp(momentum * 2, -12, 12)

    if 48 <= rsi <= 65:
        score += 10
    elif rsi > 72 or rsi < 35:
        score -= 10

    if volume_ratio >= 1.2:
        score += 8
    elif volume_ratio < 0.7:
        score -= 8

    return {
        "score": clamp(score, 0, 100),
        "rsi": rsi,
        "volume_ratio": volume_ratio,
        "atr": atr,
        "price": current,
        "candles": len(closed)
    }


# ============================================================
# SEMBOL ANALIZI
# ============================================================

def analyze_symbol(symbol):
    daily = get_klines(symbol, "1d", 100)
    four_hour = get_klines(symbol, "4h", 100)

    d = calculate_timeframe_score(daily, "1d")
    h = calculate_timeframe_score(four_hour, "4h")

    weekly = None
    weekly_error = None

    try:
        weekly_data = get_klines(symbol, "1w", 40)
        weekly = calculate_timeframe_score(
            weekly_data,
            "1w"
        )

    except Exception as error:
        weekly_error = str(error)[:120]

    price = h["price"]

    if price <= 0:
        raise ValueError("Geçersiz fiyat")

    daily_atr_percent = d["atr"] / price * 100
    four_hour_atr_percent = h["atr"] / price * 100

    # Haftalık veri yoksa haftalık ağırlık kaldırılır.
    # Günlük ve 4 saatlik ağırlıklar yeniden ölçeklenir.
    if weekly is not None:
        combined = (
            d["score"] * DAILY_WEIGHT
            + h["score"] * FOUR_HOUR_WEIGHT
            + weekly["score"] * WEEKLY_WEIGHT
        )

        effective_weights = {
            "daily": DAILY_WEIGHT,
            "four_hour": FOUR_HOUR_WEIGHT,
            "weekly": WEEKLY_WEIGHT
        }

    else:
        remaining_weight = DAILY_WEIGHT + FOUR_HOUR_WEIGHT

        combined = (
            d["score"] * (DAILY_WEIGHT / remaining_weight)
            + h["score"] * (FOUR_HOUR_WEIGHT / remaining_weight)
        )

        effective_weights = {
            "daily": DAILY_WEIGHT / remaining_weight,
            "four_hour": FOUR_HOUR_WEIGHT / remaining_weight,
            "weekly": 0.0
        }

    reasons = []

    if d["score"] < MIN_DAILY_SCORE:
        reasons.append("Günlük puan yetersiz")

    if h["score"] < MIN_4H_SCORE:
        reasons.append("4 saatlik puan yetersiz")

    if weekly is not None:
        if weekly["score"] < MIN_WEEKLY_SCORE:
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

    costs = price * (FEE_RATE * 2 + SLIPPAGE * 2)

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
            round(weekly["score"], 2)
            if weekly else None
        ),
        "weekly_available": weekly is not None,
        "weekly_error": weekly_error,
        "daily_weight_used": effective_weights["daily"],
        "four_hour_weight_used": effective_weights["four_hour"],
        "weekly_weight_used": effective_weights["weekly"],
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


# ============================================================
# PORTFOY DURUMU VE ESKI VERI DONUSUMU
# ============================================================

def default_state():
    return {
        "version": VERSION,
        "initial_cash": STARTING_CASH,
        "initial_balance": STARTING_CASH,
        "cash": STARTING_CASH,
        "positions": {},
        "trades": [],
        "history": [],
        "cooldowns": {},
        "last_alerts": {},
        "shadow_active": [],
        "shadow_history": [],
        "daily_date": "",
        "daily_start_equity": STARTING_CASH,
        "daily_loss_locked": False,
        "scan_count": 0,
        "performance": {},
        "accounting_ledger": [],
        "accounting_baseline": None,
        "migration_notes": []
    }


def normalize_positions(raw_positions):
    """
    Eski sürümlerde positions listeydi.
    Yeni sürümde positions sözlük olarak tutulur.

    Liste biçimindeki kayıtlar sembol anahtarıyla sözlüğe çevrilir.
    Kayıtlar silinmez.
    """

    converted = {}

    if isinstance(raw_positions, dict):
        source = raw_positions.items()

    elif isinstance(raw_positions, list):
        source = []

        for position in raw_positions:
            if not isinstance(position, dict):
                continue

            symbol = position.get("symbol")

            if symbol:
                source.append((symbol, position))

    else:
        source = []

    for key, value in source:
        if not isinstance(value, dict):
            continue

        position = dict(value)

        symbol = (
            position.get("symbol")
            or str(key)
        )

        if not symbol:
            continue

        position["symbol"] = symbol

        if "entry_price" not in position:
            position["entry_price"] = number(
                position.get("entry")
            )

        if "entry" not in position:
            position["entry"] = number(
                position.get("entry_price")
            )

        if "cost_tl" not in position:
            position["cost_tl"] = number(
                position.get("cost")
            )

        if "cost" not in position:
            position["cost"] = number(
                position.get("cost_tl")
            )

        if "last_price" not in position:
            position["last_price"] = number(
                position.get("entry_price")
            )

        if "quote_asset" not in position:
            position["quote_asset"] = symbol_quote(symbol)

        converted[symbol] = position

    return converted


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)

    if not isinstance(state, dict):
        raise RuntimeError(
            "paper_state.json geçerli bir JSON sözlüğü değil."
        )

    defaults = default_state()

    for key, value in defaults.items():
        if key not in state or state[key] is None:
            state[key] = value

    # KRITIK DUZELTME:
    # positions ister liste ister sözlük olsun normalize edilir.
    old_positions = state.get("positions")
    state["positions"] = normalize_positions(old_positions)

    if isinstance(old_positions, list):
        state.setdefault("migration_notes", []).append(
            f"{len(state['positions'])} eski pozisyon liste biçiminden sözlüğe dönüştürüldü."
        )

    for key in (
        "trades",
        "history",
        "shadow_active",
        "shadow_history",
        "accounting_ledger",
        "migration_notes"
    ):
        if not isinstance(state.get(key), list):
            state[key] = []

    for key in (
        "cooldowns",
        "last_alerts",
        "performance"
    ):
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

    state["scan_count"] = int(
        number(state.get("scan_count"))
    )

    state["daily_loss_locked"] = bool(
        state.get("daily_loss_locked", False)
    )

    return state


def save_state(state):
    state["version"] = VERSION
    state["updated_at"] = iso_now()

    # Kaydetmeden önce de veri tipini doğrula.
    state["positions"] = normalize_positions(
        state.get("positions")
    )

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False
        )

    os.replace(temporary, STATE_FILE)


# ============================================================
# MUHASEBE
# ============================================================

def add_ledger_entry(state, event, amount, symbol=""):
    state.setdefault("accounting_ledger", []).append({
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
        if not isinstance(trade, dict):
            unclassified += 1
            continue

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

    classified = (
        len(wins) + len(losses) + breakeven
    )

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else (999.0 if total_profit > 0 else 0.0)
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


def calculate_equity(state, price_cache=None):
    """
    positions artık sözlük biçiminde tutulur.
    Eski liste verisi de her çağrıda güvenli biçimde dönüştürülür.
    """

    state["positions"] = normalize_positions(
        state.get("positions")
    )

    total = number(state.get("cash"))
    price_cache = price_cache or {}

    for symbol, position in state["positions"].items():
        quantity = number(position.get("quantity"))
        quote = (
            position.get("quote_asset")
            or symbol_quote(symbol)
        )

        price = number(price_cache.get(symbol))

        if price <= 0:
            try:
                price = get_ticker_price(symbol)
            except Exception:
                price = number(position.get("last_price"))

        try:
            rate = get_quote_to_tl_rate(quote)
        except Exception:
            rate = 0.0

        if price > 0:
            position["last_price"] = price

        if rate > 0:
            total += quantity * price * rate

    return total


def initialize_daily(state, prices=None):
    today = utc_now().date().isoformat()

    equity = calculate_equity(state, prices)

    if state.get("daily_date") != today:
        state["daily_date"] = today
        state["daily_start_equity"] = equity
        state["daily_loss_locked"] = False

    start_equity = number(
        state.get("daily_start_equity"),
        equity
    )

    if start_equity <= 0:
        start_equity = equity
        state["daily_start_equity"] = equity

    daily_change = (
        (equity / start_equity - 1) * 100
        if start_equity > 0 else 0
    )

    if daily_change <= -MAX_DAILY_LOSS_PERCENT:
        state["daily_loss_locked"] = True

    return {
        "equity": equity,
        "start_equity": start_equity,
        "change_percent": daily_change,
        "locked": state["daily_loss_locked"]
    }


def calculate_ledger_check(state):
    baseline = state.get("accounting_baseline")

    if not isinstance(baseline, dict):
        return None

    expected_cash = number(baseline.get("cash"))

    for entry in state.get("accounting_ledger", []):
        expected_cash += number(
            entry.get("cash_change")
        )

    return number(state.get("cash")) - expected_cash


def initialize_accounting_audit(state):
    if state.get("accounting_baseline") is not None:
        return

    performance = calculate_performance(state)

    initial = number(state.get("initial_cash"))
    cash = number(state.get("cash"))

    state["accounting_baseline"] = {
        "created": iso_now(),
        "cash": cash,
        "closed_trade_count": len(
            state.get("trades", [])
        ),
        "closed_trade_result": performance["total_result"],
        "initial_cash": initial
    }


# ============================================================
# SANAL POZISYON ACMA VE KAPATMA
# ============================================================

def open_paper_position(state, analysis):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik: Gerçek emir gönderimi kapalı."
        )

    state["positions"] = normalize_positions(
        state.get("positions")
    )

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    symbol = analysis["symbol"]

    if symbol in state["positions"]:
        return False

    quote = symbol_quote(symbol)

    try:
        rate = get_quote_to_tl_rate(quote)
    except Exception:
        return False

    if rate <= 0:
        return False

    cash = number(state.get("cash"))

    allocation = min(
        cash,
        number(state.get("initial_cash"))
        * MAX_POSITION_CASH_PERCENT
    )

    if allocation <= 1:
        return False

    entry_price = (
        number(analysis["price"]) * (1 + SLIPPAGE)
    )

    if entry_price <= 0:
        return False

    quantity_quote = allocation / rate
    quantity = quantity_quote / entry_price

    entry_fee_quote = quantity_quote * FEE_RATE

    total_cost_tl = (
        quantity_quote + entry_fee_quote
    ) * rate

    if total_cost_tl > cash:
        return False

    atr = number(analysis["atr"])

    if atr <= 0:
        return False

    state["cash"] = cash - total_cost_tl

    add_ledger_entry(
        state,
        "OPEN",
        -total_cost_tl,
        symbol
    )

    position = {
        "symbol": symbol,
        "entry": entry_price,
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": total_cost_tl,
        "cost_tl": total_cost_tl,
        "entry_fee": entry_fee_quote * rate,
        "stop": entry_price - atr * STOP_ATR_MULTIPLIER,
        "initial_stop": entry_price - atr * STOP_ATR_MULTIPLIER,
        "target": entry_price + atr * TARGET_ATR_MULTIPLIER,
        "peak_price": entry_price,
        "last_price": entry_price,
        "opened": iso_now(),
        "entry_score": analysis["score"],
        "quote_asset": quote,
        "trailing_active": False
    }

    state["positions"][symbol] = position

    return True


def close_paper_position(state, symbol, exit_price, reason):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik: Gerçek emir gönderimi kapalı."
        )

    state["positions"] = normalize_positions(
        state.get("positions")
    )

    position = state["positions"].get(symbol)

    if not position:
        return False

    quote = (
        position.get("quote_asset")
        or symbol_quote(symbol)
    )

    try:
        rate = get_quote_to_tl_rate(quote)
    except Exception:
        return False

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
        "entry_fee_tl": number(position.get("entry_fee")),
        "exit_fee_tl": exit_fee * rate,
        "pnl_tl": pnl_tl,
        "pnl": pnl_tl,
        "reason": reason,
        "opened": position.get("opened"),
        "closed": iso_now()
    }

    state.setdefault("trades", []).append(trade)
    state.setdefault("history", []).append(trade.copy())

    del state["positions"][symbol]

    state.setdefault("cooldowns", {})[symbol] = iso_now()

    return trade


def manage_positions(state, prices=None):
    messages = []
    prices = prices or {}

    state["positions"] = normalize_positions(
        state.get("positions")
    )

    for symbol in list(state["positions"].keys()):
        position = state["positions"].get(symbol)

        if not position:
            continue

        price = number(prices.get(symbol))

        if price <= 0:
            try:
                price = get_ticker_price(symbol)
            except Exception:
                continue

        if price <= 0:
            continue

        position["last_price"] = price

        entry = number(
            position.get("entry_price", position.get("entry"))
        )

        if entry <= 0:
            continue

        peak = max(
            number(position.get("peak_price"), entry),
            price
        )

        position["peak_price"] = peak

        change_percent = (price / entry - 1) * 100

        stop = number(position.get("stop"))
        target = number(position.get("target"))

        if change_percent >= BREAK_EVEN_ACTIVATION_PERCENT:
            break_even_stop = entry * (1 + FEE_RATE * 2)

            if break_even_stop > stop:
                position["stop"] = break_even_stop
                stop = break_even_stop

        if change_percent >= TRAILING_ACTIVATION_PERCENT:
            trailing_stop = (
                peak * (1 - TRAILING_DISTANCE_PERCENT / 100)
            )

            if trailing_stop > stop:
                position["stop"] = trailing_stop
                position["trailing_active"] = True
                stop = trailing_stop

        if price <= stop:
            trade = close_paper_position(
                state,
                symbol,
                price,
                "STOP / TRAILING"
            )

            if trade:
                messages.append(
                    f"🔴 SANAL SATIŞ: {symbol}\n"
                    f"Çıkış: {price:.8f}\n"
                    f"Net sonuç: {trade['pnl_tl']:+.2f} TL\n"
                    f"Neden: {trade['reason']}"
                )

        elif target > 0 and price >= target:
            trade = close_paper_position(
                state,
                symbol,
                price,
                "HEDEF"
            )

            if trade:
                messages.append(
                    f"🟢 SANAL SATIŞ: {symbol}\n"
                    f"Çıkış: {price:.8f}\n"
                    f"Net sonuç: {trade['pnl_tl']:+.2f} TL\n"
                    "Neden: Hedef fiyat"
                )

    return messages


# ============================================================
# GOLGE SINYAL TAKIBI
# ============================================================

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
        "weekly_available": analysis["weekly_available"],
        "daily_atr_percent": analysis["daily_atr_percent"],
        "four_hour_atr_percent": analysis["four_hour_atr_percent"],
        "volume_ratio": analysis["volume_ratio"],
        "snapshots": {},
        "completed": None,
        "cohort_version": VERSION
    })


def update_shadow_history(state, prices=None):
    now = utc_now()
    prices = prices or {}

    remaining = []

    for record in state["shadow_active"]:
        created = parse_time(record.get("created"))
        entry = number(record.get("entry_price"))
        symbol = record.get("symbol")

        if not created or entry <= 0 or not symbol:
            continue

        price = number(prices.get(symbol))

        if price <= 0:
            try:
                price = get_ticker_price(symbol)
            except Exception:
                remaining.append(record)
                continue

        elapsed = (
            now - created
        ).total_seconds() / 3600

        snapshots = record.setdefault("snapshots", {})

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)

            if key in snapshots:
                continue

            if elapsed < horizon:
                continue

            snapshots[key] = {
                "price": price,
                "change_percent": (price / entry - 1) * 100,
                "recorded": now.isoformat(),
                "actual_elapsed_hours": elapsed,
                "delay_minutes": max(
                    0,
                    (elapsed - horizon) * 60
                )
            }

        if all(
            str(horizon) in snapshots
            for horizon in SHADOW_HORIZONS
        ):
            record["completed"] = now.isoformat()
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
    pending = []
    elapsed_values = []
    delay_values = []

    for record in records:
        snapshots = record.get("snapshots", {})

        snapshot = (
            snapshots.get(key)
            if isinstance(snapshots, dict)
            else None
        )

        if isinstance(snapshot, dict):
            value = snapshot.get("change_percent")

            if value is None:
                continue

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

        else:
            created = parse_time(record.get("created"))

            if created:
                age = (
                    utc_now() - created
                ).total_seconds() / 3600

                if age < horizon:
                    pending.append(record)

    wins = sum(1 for value in measured if value > 0)
    losses = sum(1 for value in measured if value < 0)

    return {
        "measured": len(measured),
        "pending": len(pending),
        "wins": wins,
        "losses": losses,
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
        "average_delay": (
            sum(delay_values) / len(delay_values)
            if delay_values else 0
        )
    }


# ============================================================
# RAPOR
# ============================================================

def build_report(
    state,
    scanned,
    analyzed,
    approved,
    rejection_counts,
    analysis_errors,
    daily_status
):
    performance = calculate_performance(state)

    initial = number(state.get("initial_cash"))
    cash = number(state.get("cash"))

    equity = calculate_equity(state)
    portfolio_result = equity - initial

    ledger_difference = calculate_ledger_check(state)

    positions_text = []

    for symbol, position in state["positions"].items():
        entry = number(
            position.get("entry_price", position.get("entry"))
        )

        last = number(position.get("last_price"))

        change = (
            (last / entry - 1) * 100
            if entry > 0 else 0
        )

        positions_text.append(
            f"{symbol}: giriş {entry:.8f} | "
            f"son {last:.8f} | "
            f"değişim %{change:+.2f}"
        )

    if not positions_text:
        positions_text = ["Açık pozisyon yok"]

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        f"API: {ACTIVE_API_BASE or 'Bilinmiyor'}",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "Haftalık veri yetersizse haftalık ağırlık çıkarılır.",
        "Günlük ve 4 saatlik ağırlıklar yeniden ölçeklenir.",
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
        f"Günlük değişim: %{daily_status['change_percent']:+.2f}",
        (
            "Günlük zarar kilidi: AKTİF"
            if daily_status["locked"]
            else "Günlük zarar kilidi: Kapalı"
        ),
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
        (
            f"Nakit kayıt kontrolü: {ledger_difference:+.4f} TL"
            if ledger_difference is not None
            else "Nakit kayıt kontrolü: Başlatılmadı"
        ),
        "--------------------------------",
        "AÇIK POZİSYONLAR",
    ]

    lines.extend(positions_text)

    lines.extend([
        "--------------------------------",
        "GÖLGE SİNYAL TAKİBİ"
    ])

    records = (
        state.get("shadow_history", [])
        + state.get("shadow_active", [])
    )

    for horizon in SHADOW_HORIZONS:
        stats = get_shadow_statistics(records, horizon)

        lines.append(
            f"{horizon} saat: {stats['measured']} ölçüm | "
            f"Bekleyen: {stats['pending']} | "
            f"Başarı %{stats['win_rate']:.1f} | "
            f"Ortalama {stats['average']:+.2f}% | "
            f"Ort. süre {stats['average_elapsed']:.2f} saat | "
            f"Ort. gecikme {stats['average_delay']:.1f} dk"
        )

    lines.extend([
        "--------------------------------",
        "EN ÇOK RED NEDENLERİ"
    ])

    for reason, count in rejection_counts.most_common(8):
        lines.append(f"{reason}: {count}")

    if analysis_errors:
        lines.extend([
            "--------------------------------",
            "ANALİZ EDİLEMEYENLERİN HATA NEDENLERİ"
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

    if state.get("migration_notes"):
        lines.extend([
            "--------------------------------",
            "VERİ DÖNÜŞÜM NOTU"
        ])

        for note in state["migration_notes"][-3:]:
            lines.append(note)

    lines.extend([
        "--------------------------------",
        "GERÇEK EMİR: KAPALI",
        "Komisyon ve kayma sanal hesaplamaya dahildir."
    ])

    return "\n".join(lines)


# ============================================================
# ANA TARAMA
# ============================================================

def run_scan():
    state = load_state()

    # Durum verisi taramanın başında kaydedilir.
    # Böylece sonraki aşamada hata olsa bile eski pozisyonlar korunur.
    save_state(state)

    initialize_accounting_audit(state)

    print(f"MASA TARAYICI {VERSION} BAŞLADI.")
    print("Sembol listesi alınıyor...")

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

    print(f"{len(symbols)} sembol taranacak.")

    analyzed = 0
    approved = []
    rejection_counts = Counter()
    analysis_errors = Counter()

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

            print(
                f"{item['symbol']}: {item['error']}"
            )

            continue

        result = item["result"]
        analyzed += 1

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

    # Güncel fiyatları toplu olarak al.
    prices = {}

    for symbol in state["positions"].keys():
        try:
            prices[symbol] = get_ticker_price(symbol)
        except Exception:
            pass

    # Açık pozisyon yönetimi.
    for message in manage_positions(state, prices):
        telegram_send(message)

    # Günlük zarar kontrolü.
    daily_status = initialize_daily(state, prices)

    # Gölge sinyallerini güncelle.
    update_shadow_history(state, prices)

    # Günlük zarar kilidi varsa yeni pozisyon açılmaz.
    if not daily_status["locked"]:
        for analysis in approved:
            if len(state["positions"]) >= MAX_POSITIONS:
                break

            symbol = analysis["symbol"]

            if symbol in state["positions"]:
                continue

            last_alert = parse_time(
                state["last_alerts"].get(symbol)
            )

            if last_alert and utc_now() - last_alert < timedelta(
                hours=ALERT_COOLDOWN_HOURS
            ):
                continue

            cooldown = parse_time(
                state["cooldowns"].get(symbol)
            )

            if cooldown and utc_now() - cooldown < timedelta(
                hours=ALERT_COOLDOWN_HOURS
            ):
                continue

            if open_paper_position(state, analysis):
                state["last_alerts"][symbol] = iso_now()

                telegram_send(
                    f"🟢 SANAL AL SİNYALİ\n"
                    f"Sembol: {symbol}\n"
                    f"Fiyat: {analysis['price']:.8f}\n"
                    f"Birleşik puan: {analysis['score']:.1f}\n"
                    f"Günlük: {analysis['daily_score']:.1f}\n"
                    f"4 saatlik: {analysis['four_hour_score']:.1f}\n"
                    f"Haftalık: "
                    f"{analysis['weekly_score'] if analysis['weekly_available'] else 'Veri yok'}\n"
                    f"RSI: {analysis['rsi']:.1f}\n"
                    f"Net ödül/risk: {analysis['reward_risk']:.2f}\n"
                    f"Gerçek emir: KAPALI"
                )

    state["scan_count"] = int(
        state.get("scan_count", 0)
    ) + 1

    report = build_report(
        state,
        len(symbols),
        analyzed,
        len(approved),
        rejection_counts,
        analysis_errors,
        daily_status
    )

    print(report)
    telegram_send(report)

    save_state(state)

    print("TARAMA TAMAMLANDI.")


def main():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik: Gerçek emir gönderimi bu sürümde kapalı tutulmalıdır."
        )

    try:
        run_scan()

    except Exception as error:
        message = (
            f"MASA TARAYICI {VERSION} HATASI\n"
            f"{type(error).__name__}: {error}"
        )

        print(message)
        telegram_send(message)

        raise


if __name__ == "__main__":
    main()
