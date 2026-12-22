# -*- coding: utf-8 -*-
# ============================================================
# MASA TARAYICI 8.7
# BINANCE SPOT | SANAL ISLEM | GOLGE SINYAL TAKIBI
# PORTFOY MUTABAKATI | GUNLUK ZARAR KONTROLU
# ESKI STATE DOSYASI UYUMLULUGU
# GERCEK EMIRLER KAPALI
# ============================================================

import os
import json
import time
import math
import urllib.request
import urllib.parse
import concurrent.futures
from datetime import datetime, timezone

VERSION = "8.7"

BASE_URL = "https://data-api.binance.vision"
BACKUP_URL = "https://api.binance.com"

STATE_FILE = "paper_state.json"

STARTING_BALANCE = 100.0
MAX_TRADE_AMOUNT = 20.0
MAX_OPEN_POSITIONS = 5

RISK_PER_TRADE = 0.01
DAILY_LOSS_LIMIT = 0.03

FEE_RATE = 0.001
SLIPPAGE_RATE = 0.0005

DAILY_WEIGHT = 0.30
FOUR_HOUR_WEIGHT = 0.50
WEEKLY_WEIGHT = 0.20

MIN_DAILY_SCORE = 50
MIN_4H_SCORE = 58
MIN_WEEKLY_SCORE = 50
MIN_COMBINED_SCORE = 72

RSI_MIN = 44
RSI_MAX = 68

MIN_VOLUME_RATIO = 0.90

MAX_DAILY_ATR = 7.5
MAX_4H_ATR = 4.5
MAX_EMA_EXTENSION = 3.5

MIN_NET_REWARD_RISK = 1.20

SHADOW_HORIZONS = {
    "4h": 4,
    "12h": 12,
    "24h": 24,
}

MAX_SHADOW_RECORDS = 1000
MAX_CLOSED_TRADES = 1000

REAL_ORDERS_ENABLED = False

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD",
    "USDP", "DAI", "USDE", "USDS", "PYUSD",
    "EURC", "USTC", "BFUSD", "USDD", "FRAX",
    "LUSD", "GUSD", "RLUSD", "USD1", "XUSD",
}

EXCLUDED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

HEADERS = {
    "User-Agent": "Mozilla/5.0 MASA-Scanner/8.7",
    "Accept": "application/json",
}


# ------------------------------------------------------------
# GENEL YARDIMCILAR
# ------------------------------------------------------------

def now_utc():
    return datetime.now(timezone.utc)


def timestamp():
    return now_utc().isoformat()


def safe_float(value, default=0.0):
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError):
        pass
    return default


def clamp(value, low, high):
    return max(low, min(high, value))


def log(message):
    print(message, flush=True)


# ------------------------------------------------------------
# HTTP / BINANCE
# ------------------------------------------------------------

def request_url(url, timeout=20):
    request = urllib.request.Request(
        url,
        headers=HEADERS
    )

    with urllib.request.urlopen(
        request,
        timeout=timeout
    ) as response:
        return response.read()


def api_get(path, params=None):
    query = urllib.parse.urlencode(params or {})
    last_error = None

    for base in (BASE_URL, BACKUP_URL):
        url = base + path

        if query:
            url += "?" + query

        try:
            raw = request_url(url)
            return json.loads(raw.decode("utf-8"))

        except Exception as error:
            last_error = error
            log(
                f"API baglanti denemesi basarisiz: "
                f"{base} | {error}"
            )

    raise RuntimeError(
        f"Binance API erisilemedi: {last_error}"
    )


def get_exchange_symbols():
    data = api_get("/api/v3/exchangeInfo")

    symbols = []

    for item in data.get("symbols", []):
        if item.get("status") != "TRADING":
            continue

        if item.get("quoteAsset") != "USDT":
            continue

        if item.get("isSpotTradingAllowed") is False:
            continue

        base = item.get("baseAsset", "")

        if base in EXCLUDED_BASES:
            continue

        if any(base.endswith(s) for s in EXCLUDED_SUFFIXES):
            continue

        symbols.append(item["symbol"])

    return symbols


def get_klines(symbol, interval, limit=100):
    data = api_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        }
    )

    if not isinstance(data, list):
        raise ValueError("Mum verisi liste degil")

    candles = []

    for row in data:
        if len(row) < 6:
            continue

        candles.append({
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5]),
        })

    return candles


# ------------------------------------------------------------
# TEKNIK HESAPLAMALAR
# ------------------------------------------------------------

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = (
            value * multiplier
            + result * (1 - multiplier)
        )

    return result


def calculate_rsi(values, period=14):
    if len(values) < period + 1:
        return None

    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    average_gain = sum(gains[-period:]) / period
    average_loss = sum(losses[-period:]) / period

    if average_loss == 0:
        return 100.0

    rs = average_gain / average_loss

    return 100 - (100 / (1 + rs))


def calculate_atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    true_ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        )

        true_ranges.append(tr)

    values = true_ranges[-period:]

    return sum(values) / len(values)


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return None

    previous = candles[-period - 1:-1]

    average = sum(
        item["volume"] for item in previous
    ) / len(previous)

    if average <= 0:
        return None

    return candles[-1]["volume"] / average


# ------------------------------------------------------------
# ZAMAN DILIMI ANALIZI
# ------------------------------------------------------------

def analyze_timeframe(candles):
    if len(candles) < 25:
        return {
            "valid": False,
            "reason": f"Yetersiz mum: {len(candles)}/25",
        }

    closes = [c["close"] for c in candles]

    price = closes[-1]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 25)
    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)
    vol_ratio = volume_ratio(candles)

    if not all(
        value is not None
        for value in (ema20, ema50, rsi, atr, vol_ratio)
    ):
        return {
            "valid": False,
            "reason": "Teknik gosterge hesaplanamadi",
        }

    if price <= 0 or ema20 <= 0:
        return {
            "valid": False,
            "reason": "Gecersiz fiyat",
        }

    atr_percent = atr / price * 100
    extension = (price - ema20) / ema20 * 100

    score = 50.0

    if price > ema20:
        score += 12
    else:
        score -= 10

    if ema20 > ema50:
        score += 12
    else:
        score -= 8

    if 50 <= rsi <= 65:
        score += 12
    elif RSI_MIN <= rsi <= RSI_MAX:
        score += 6
    elif rsi > RSI_MAX:
        score -= 12
    else:
        score -= 8

    if vol_ratio >= 1.5:
        score += 10
    elif vol_ratio >= 1.1:
        score += 7
    elif vol_ratio >= MIN_VOLUME_RATIO:
        score += 3
    else:
        score -= 10

    if extension > MAX_EMA_EXTENSION:
        score -= 15

    score = clamp(score, 0, 100)

    return {
        "valid": True,
        "score": round(score, 2),
        "price": price,
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi,
        "atr": atr,
        "atr_percent": atr_percent,
        "volume_ratio": vol_ratio,
        "extension": extension,
    }


# ------------------------------------------------------------
# SEMBOL ANALIZI
# ------------------------------------------------------------

def analyze_symbol(symbol):
    result = {
        "symbol": symbol,
        "approved": False,
        "reason": "",
    }

    try:
        daily_candles = get_klines(symbol, "1d", 60)
        four_hour_candles = get_klines(symbol, "4h", 60)
        weekly_candles = get_klines(symbol, "1w", 60)

        daily = analyze_timeframe(daily_candles)
        four_hour = analyze_timeframe(four_hour_candles)

        if not daily["valid"]:
            result["reason"] = "Gunluk: " + daily["reason"]
            return result

        if not four_hour["valid"]:
            result["reason"] = "4 saatlik: " + four_hour["reason"]
            return result

        weekly = analyze_timeframe(weekly_candles)
        weekly_available = weekly["valid"]

        if daily["score"] < MIN_DAILY_SCORE:
            result["reason"] = "Gunluk puan yetersiz"
            return result

        if four_hour["score"] < MIN_4H_SCORE:
            result["reason"] = "4 saatlik puan yetersiz"
            return result

        if daily["volume_ratio"] < MIN_VOLUME_RATIO:
            result["reason"] = "Hacim filtresi"
            return result

        if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
            result["reason"] = "Hacim filtresi"
            return result

        if daily["atr_percent"] > MAX_DAILY_ATR:
            result["reason"] = "Gunluk oynaklik siniri"
            return result

        if four_hour["atr_percent"] > MAX_4H_ATR:
            result["reason"] = "4 saatlik oynaklik siniri"
            return result

        if daily["extension"] > MAX_EMA_EXTENSION:
            result["reason"] = "EMA20 uzama siniri"
            return result

        if not RSI_MIN <= four_hour["rsi"] <= RSI_MAX:
            result["reason"] = "RSI filtresi"
            return result

        if weekly_available:
            if weekly["score"] < MIN_WEEKLY_SCORE:
                result["reason"] = "Haftalik puan yetersiz"
                return result

            combined = (
                daily["score"] * DAILY_WEIGHT
                + four_hour["score"] * FOUR_HOUR_WEIGHT
                + weekly["score"] * WEEKLY_WEIGHT
            )

        else:
            total_weight = DAILY_WEIGHT + FOUR_HOUR_WEIGHT

            combined = (
                daily["score"] * DAILY_WEIGHT
                + four_hour["score"] * FOUR_HOUR_WEIGHT
            ) / total_weight

        if combined < MIN_COMBINED_SCORE:
            result["reason"] = "Birlesik puan yetersiz"
            return result

        price = four_hour["price"]
        atr = four_hour["atr"]

        stop = price - atr * 1.5
        target = price + atr * 2.0

        risk = price - stop
        reward = target - price

        if risk <= 0:
            result["reason"] = "Gecersiz risk hesabi"
            return result

        costs = price * (
            FEE_RATE * 2 + SLIPPAGE_RATE * 2
        )

        net_reward = reward - costs
        net_risk = risk + costs

        reward_risk = (
            net_reward / net_risk
            if net_risk > 0 else 0
        )

        if reward_risk < MIN_NET_REWARD_RISK:
            result["reason"] = "Net odul/risk yetersiz"
            return result

        result.update({
            "approved": True,
            "reason": "Onaylandi",
            "score": round(combined, 2),
            "price": price,
            "stop": stop,
            "target": target,
            "reward_risk": reward_risk,
            "daily_score": daily["score"],
            "four_hour_score": four_hour["score"],
            "weekly_score": (
                weekly["score"] if weekly_available else None
            ),
        })

        return result

    except Exception as error:
        result["reason"] = (
            f"{type(error).__name__}: {error}"
        )
        return result


# ------------------------------------------------------------
# PORTFOY DURUMU
# ------------------------------------------------------------

def default_state():
    return {
        "version": VERSION,
        "initial_balance": STARTING_BALANCE,
        "cash": STARTING_BALANCE,
        "positions": {},
        "closed_trades": [],
        "shadow": [],
        "daily": {
            "date": now_utc().date().isoformat(),
            "start_equity": STARTING_BALANCE,
            "locked": False,
        },
        "ledger": [],
        "last_scan": None,
    }


def normalize_state(state):
    """
    Eski surumlerden gelen state dosyalarini tamamlar.
    Ozellikle eksik daily.locked alanini ekler.
    """

    if not isinstance(state, dict):
        raise ValueError("State dosyasi sozluk formatinda degil.")

    state.setdefault("version", VERSION)
    state.setdefault("initial_balance", STARTING_BALANCE)
    state.setdefault("cash", STARTING_BALANCE)
    state.setdefault("positions", {})
    state.setdefault("closed_trades", [])
    state.setdefault("shadow", [])
    state.setdefault("ledger", [])
    state.setdefault("last_scan", None)

    if not isinstance(state["positions"], dict):
        state["positions"] = {}

    if not isinstance(state["closed_trades"], list):
        state["closed_trades"] = []

    if not isinstance(state["shadow"], list):
        state["shadow"] = []

    if not isinstance(state["ledger"], list):
        state["ledger"] = []

    if not isinstance(state["daily"], dict):
        state["daily"] = {}

    daily = state["daily"]

    daily.setdefault(
        "date",
        now_utc().date().isoformat()
    )

    daily.setdefault(
        "start_equity",
        safe_float(state.get("initial_balance"), STARTING_BALANCE)
    )

    # KRITIK HATA DUZELTMESI:
    # Eski dosyada locked alani yoksa False olarak eklenir.
    daily.setdefault("locked", False)

    # Bozuk degerleri guvenli varsayilana cevir.
    daily["locked"] = bool(daily.get("locked", False))

    daily["start_equity"] = safe_float(
        daily.get("start_equity"),
        safe_float(state.get("initial_balance"), STARTING_BALANCE)
    )

    if daily["start_equity"] <= 0:
        daily["start_equity"] = safe_float(
            state.get("initial_balance"),
            STARTING_BALANCE
        )

    state["cash"] = safe_float(
        state.get("cash"),
        STARTING_BALANCE
    )

    state["initial_balance"] = safe_float(
        state.get("initial_balance"),
        STARTING_BALANCE
    )

    return state


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            state = json.load(file)

        state = normalize_state(state)

        log(
            f"State dosyasi yuklendi. "
            f"Surum: {state.get('version', 'bilinmiyor')}"
        )

        return state

    except Exception as error:
        log(f"Durum dosyasi okunamadi: {error}")

        raise RuntimeError(
            "Portfoy dosyasi bozuk. "
            "Yeni bakiye olusturulmadi."
        )


def save_state(state):
    state = normalize_state(state)

    state["version"] = VERSION
    state["last_scan"] = timestamp()

    temporary = STATE_FILE + ".tmp"

    with open(
        temporary,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


# ------------------------------------------------------------
# FIYAT VE PORTFOY HESABI
# ------------------------------------------------------------

def get_current_price(symbol):
    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": symbol}
    )

    price = safe_float(data.get("price"))

    if price <= 0:
        raise ValueError(f"{symbol} gecersiz fiyat dondurdu.")

    return price


def position_market_value(position, current_price):
    quantity = safe_float(position.get("quantity"))

    return quantity * current_price


def position_cost(position):
    return safe_float(position.get("cost"))


def portfolio_snapshot(state):
    state = normalize_state(state)

    cash = safe_float(state.get("cash"))

    market_value = 0.0
    cost_basis = 0.0
    unrealized = 0.0
    details = []

    for symbol, position in state["positions"].items():
        price = get_current_price(symbol)

        quantity = safe_float(position.get("quantity"))
        cost = position_cost(position)

        value = quantity * price

        market_value += value
        cost_basis += cost
        unrealized += value - cost

        details.append({
            "symbol": symbol,
            "price": price,
            "quantity": quantity,
            "cost": cost,
            "value": value,
            "unrealized": value - cost,
        })

    equity = cash + market_value

    return {
        "cash": cash,
        "market_value": market_value,
        "cost_basis": cost_basis,
        "unrealized": unrealized,
        "equity": equity,
        "details": details,
    }


def closed_net_result(state):
    return sum(
        safe_float(item.get("net_pnl"))
        for item in state["closed_trades"]
    )


def expected_equity(state, snapshot):
    initial = safe_float(state["initial_balance"])
    realized = closed_net_result(state)

    return initial + realized + snapshot["unrealized"]


def reconcile_portfolio(state, snapshot):
    expected = expected_equity(state, snapshot)
    actual = snapshot["equity"]

    difference = actual - expected

    tolerance = 0.05

    return {
        "expected": expected,
        "actual": actual,
        "difference": difference,
        "ok": abs(difference) <= tolerance,
    }


# ------------------------------------------------------------
# GUNLUK ZARAR KILIDI
# ------------------------------------------------------------

def update_daily_state(state, current_equity):
    state = normalize_state(state)

    today = now_utc().date().isoformat()
    daily = state["daily"]

    if daily.get("date") != today:
        daily["date"] = today
        daily["start_equity"] = current_equity
        daily["locked"] = False

    start_equity = safe_float(
        daily.get("start_equity"),
        current_equity
    )

    if start_equity <= 0:
        start_equity = current_equity
        daily["start_equity"] = current_equity

    if start_equity <= 0:
        daily_change = 0.0
    else:
        daily_change = (
            (current_equity - start_equity)
            / start_equity
            * 100
        )

    if daily_change <= -(DAILY_LOSS_LIMIT * 100):
        daily["locked"] = True

    return daily_change


# ------------------------------------------------------------
# SANAL ISLEMLER
# ------------------------------------------------------------

def open_position(state, signal):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Bu surumde gercek emir sistemi devre disidir."
        )

    state = normalize_state(state)

    symbol = signal["symbol"]

    if symbol in state["positions"]:
        return False

    if len(state["positions"]) >= MAX_OPEN_POSITIONS:
        return False

    price = safe_float(signal.get("price"))

    if price <= 0:
        return False

    amount = min(
        MAX_TRADE_AMOUNT,
        safe_float(state["cash"])
    )

    if amount <= 0:
        return False

    execution_price = price * (1 + SLIPPAGE_RATE)

    quantity_before_fee = amount / execution_price
    quantity = quantity_before_fee * (1 - FEE_RATE)

    if quantity <= 0:
        return False

    state["cash"] -= amount

    state["positions"][symbol] = {
        "symbol": symbol,
        "entry_price": execution_price,
        "quantity": quantity,
        "cost": amount,
        "stop": signal["stop"],
        "target": signal["target"],
        "opened": timestamp(),
        "entry_score": signal["score"],
        "highest_price": execution_price,
    }

    state["ledger"].append({
        "type": "OPEN",
        "symbol": symbol,
        "amount": amount,
        "time": timestamp(),
    })

    return True


def close_position(state, symbol, price, reason):
    state = normalize_state(state)

    position = state["positions"].get(symbol)

    if not position:
        return False

    quantity = safe_float(position.get("quantity"))

    if quantity <= 0:
        log(f"{symbol}: Pozisyon miktari gecersiz, kapatilamadi.")
        return False

    execution_price = price * (1 - SLIPPAGE_RATE)

    gross = quantity * execution_price
    fee = gross * FEE_RATE
    proceeds = gross - fee

    cost = safe_float(position.get("cost"))
    net_pnl = proceeds - cost

    state["cash"] += proceeds

    record = {
        "symbol": symbol,
        "entry_price": safe_float(position.get("entry_price")),
        "exit_price": execution_price,
        "quantity": quantity,
        "cost": cost,
        "proceeds": proceeds,
        "net_pnl": net_pnl,
        "reason": reason,
        "opened": position.get("opened"),
        "closed": timestamp(),
    }

    state["closed_trades"].append(record)

    state["ledger"].append({
        "type": "CLOSE",
        "symbol": symbol,
        "amount": proceeds,
        "pnl": net_pnl,
        "time": timestamp(),
    })

    state["closed_trades"] = (
        state["closed_trades"][-MAX_CLOSED_TRADES:]
    )

    del state["positions"][symbol]

    return True


def manage_positions(state):
    state = normalize_state(state)

    for symbol in list(state["positions"].keys()):
        position = state["positions"][symbol]

        try:
            price = get_current_price(symbol)

            position["highest_price"] = max(
                safe_float(position.get("highest_price")),
                price
            )

            entry = safe_float(position.get("entry_price"))
            stop = safe_float(position.get("stop"))
            target = safe_float(position.get("target"))

            change = (
                (price - entry) / entry * 100
                if entry > 0 else 0
            )

            if change >= 3.0:
                trailing_stop = (
                    position["highest_price"] * 0.98
                )

                position["stop"] = max(
                    stop,
                    trailing_stop
                )

            if price <= safe_float(position.get("stop")):
                close_position(
                    state,
                    symbol,
                    price,
                    "STOP"
                )

            elif price >= target:
                close_position(
                    state,
                    symbol,
                    price,
                    "HEDEF"
                )

        except Exception as error:
            log(
                f"Pozisyon kontrol hatasi "
                f"{symbol}: {error}"
            )


# ------------------------------------------------------------
# GOLGE SINYAL TAKIBI
# ------------------------------------------------------------

def add_shadow_signal(state, signal):
    state = normalize_state(state)

    state["shadow"].append({
        "symbol": signal["symbol"],
        "entry_price": signal["price"],
        "score": signal["score"],
        "created": timestamp(),
        "created_epoch": time.time(),
        "measurements": {},
    })

    state["shadow"] = (
        state["shadow"][-MAX_SHADOW_RECORDS:]
    )


def update_shadow(state):
    state = normalize_state(state)

    now = time.time()

    for item in state["shadow"]:
        entry = safe_float(item.get("entry_price"))

        if entry <= 0:
            continue

        if not isinstance(item.get("measurements"), dict):
            item["measurements"] = {}

        elapsed = now - safe_float(
            item.get("created_epoch")
        )

        for horizon, hours in SHADOW_HORIZONS.items():
            if horizon in item["measurements"]:
                continue

            if elapsed < hours * 3600:
                continue

            try:
                price = get_current_price(item["symbol"])

                change = (
                    (price - entry) / entry * 100
                )

                item["measurements"][horizon] = {
                    "price": price,
                    "change_percent": change,
                    "measured": timestamp(),
                }

            except Exception as error:
                log(
                    f"Golge olcum hatasi "
                    f"{item.get('symbol')} {horizon}: {error}"
                )


def shadow_statistics(state):
    state = normalize_state(state)

    result = {}

    for horizon in SHADOW_HORIZONS:
        values = []

        for item in state["shadow"]:
            measurements = item.get("measurements", {})

            if not isinstance(measurements, dict):
                continue

            measurement = measurements.get(horizon)

            if measurement:
                values.append(
                    safe_float(
                        measurement.get("change_percent")
                    )
                )

        wins = sum(
            1 for value in values if value > 0
        )

        result[horizon] = {
            "count": len(values),
            "pending": sum(
                1
                for item in state["shadow"]
                if horizon not in item.get("measurements", {})
            ),
            "wins": wins,
            "win_rate": (
                wins / len(values) * 100
                if values else 0
            ),
            "average": (
                sum(values) / len(values)
                if values else 0
            ),
        }

    return result


# ------------------------------------------------------------
# PERFORMANS
# ------------------------------------------------------------

def performance_statistics(state):
    state = normalize_state(state)

    trades = state["closed_trades"]

    profits = [
        safe_float(item.get("net_pnl"))
        for item in trades
        if safe_float(item.get("net_pnl")) > 0
    ]

    losses = [
        safe_float(item.get("net_pnl"))
        for item in trades
        if safe_float(item.get("net_pnl")) < 0
    ]

    wins = len(profits)
    loss_count = len(losses)
    total = len(trades)

    gross_profit = sum(profits)
    gross_loss = abs(sum(losses))

    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0 else 0
    )

    net = sum(
        safe_float(item.get("net_pnl"))
        for item in trades
    )

    return {
        "total": total,
        "wins": wins,
        "losses": loss_count,
        "breakeven": total - wins - loss_count,
        "win_rate": (
            wins / total * 100
            if total else 0
        ),
        "profit_factor": profit_factor,
        "net": net,
        "average": net / total if total else 0,
    }


# ------------------------------------------------------------
# RED NEDENLERI
# ------------------------------------------------------------

def count_rejections(results):
    counts = {}

    for result in results:
        if result["approved"]:
            continue

        reason = result.get("reason", "Bilinmiyor")

        counts[reason] = counts.get(reason, 0) + 1

    return sorted(
        counts.items(),
        key=lambda item: item[1],
        reverse=True
    )


# ------------------------------------------------------------
# RAPOR
# ------------------------------------------------------------

def build_report(
    state,
    results,
    errors,
    snapshot,
    reconciliation,
    daily_change,
    shadow_stats
):
    state = normalize_state(state)

    performance = performance_statistics(state)

    approved = [
        item for item in results
        if item["approved"]
    ]

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {now_utc().strftime('%Y-%m-%d %H:%M UTC')}",
        "API: " + BASE_URL,
        "Puanlar kazanma olasiligi degildir.",
        "Gercek emir gonderimi kapali.",
        "Haftalik veri yetersizse haftalik agirlik cikarilir.",
        "Gunluk ve 4 saatlik agirliklar yeniden olceklenir.",
        "-" * 40,
        f"Taranan: {len(results) + len(errors)}",
        f"Analiz edilen: {len(results)}",
        f"Analiz hatasi: {len(errors)}",
        f"Birlesik AL adayi: {len(approved)}",
        f"Acik sanal pozisyon: {len(state['positions'])}",
        "-" * 40,
        "SANAL PORTFOY",
        f"Baslangic: {state['initial_balance']:.2f} TL",
        f"Nakit: {snapshot['cash']:.2f} TL",
        f"Acik pozisyon piyasa degeri: {snapshot['market_value']:.2f} TL",
        f"Toplam deger: {snapshot['equity']:.2f} TL",
        f"Toplam sonuc: {snapshot['equity'] - state['initial_balance']:+.2f} TL",
        f"Gunluk degisim: %{daily_change:+.2f}",
        "Gunluk zarar kilidi: " + (
            "AKTIF" if state["daily"].get("locked", False) else "PASIF"
        ),
        "-" * 40,
        "PORTFOY MUTABAKATI",
        f"Kapanan islemler net sonucu: {closed_net_result(state):+.2f} TL",
        f"Acik pozisyon gerceklesmemis sonucu: {snapshot['unrealized']:+.2f} TL",
        f"Beklenen portfoy degeri: {reconciliation['expected']:.2f} TL",
        f"Gercek portfoy degeri: {reconciliation['actual']:.2f} TL",
        f"Aciklanamayan fark: {reconciliation['difference']:+.4f} TL",
        "Mutabakat: " + (
            "BASARILI"
            if reconciliation["ok"]
            else "HATALI - YENI ISLEM YASAK"
        ),
        "-" * 40,
        "ISLEM PERFORMANSI",
        f"Kapanan kayit: {performance['total']}",
        (
            f"Kar / Zarar / Basabasa: "
            f"{performance['wins']} / "
            f"{performance['losses']} / "
            f"{performance['breakeven']}"
        ),
        f"Basari orani: %{performance['win_rate']:.1f}",
        f"Kar faktoru: {performance['profit_factor']:.3f}",
        f"Islem basina sonuc: {performance['average']:+.4f} TL",
        f"Islem kayitlarinin net toplami: {performance['net']:+.2f} TL",
        "-" * 40,
        "ACIK POZISYONLAR",
    ]

    if not snapshot["details"]:
        lines.append("Acik pozisyon yok.")

    for item in snapshot["details"]:
        entry = (
            item["cost"] / item["quantity"]
            if item["quantity"] > 0 else 0
        )

        change = (
            (item["price"] - entry) / entry * 100
            if entry > 0 else 0
        )

        lines.append(
            f"{item['symbol']}: giris "
            f"{entry:.8f} | "
            f"son {item['price']:.8f} | "
            f"degisim %{change:+.2f}"
        )

    lines.extend([
        "-" * 40,
        "GOLGE SINYAL TAKIBI",
    ])

    for horizon, stats in shadow_stats.items():
        lines.append(
            f"{horizon}: {stats['count']} olcum | "
            f"Bekleyen: {stats['pending']} | "
            f"Basari %{stats['win_rate']:.1f} | "
            f"Ortalama {stats['average']:+.2f}%"
        )

    lines.extend([
        "-" * 40,
        "EN COK RED NEDENLERI",
    ])

    for reason, count in count_rejections(results)[:10]:
        lines.append(f"{reason}: {count}")

    if errors:
        lines.extend([
            "-" * 40,
            "ANALIZ HATALARI",
        ])

        for item in errors[:15]:
            lines.append(
                f"{item['symbol']}: {item['reason']}"
            )

    lines.extend([
        "-" * 40,
        "GERCEK EMIR: KAPALI",
        "Komisyon ve kayma sanal hesaplamaya dahildir.",
        "Sinyal puani kazanc olasiligi degildir.",
    ])

    return "\n".join(lines)


# ------------------------------------------------------------
# TELEGRAM
# ------------------------------------------------------------

def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        log("Telegram ayarlari bulunamadi.")
        return

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind("\n", 0, 3900)

        if split_at < 1000:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    for chunk in chunks:
        payload = urllib.parse.urlencode({
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": "true",
        }).encode("utf-8")

        request = urllib.request.Request(
            url,
            data=payload,
            headers=HEADERS
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=20
            ) as response:
                response.read()

        except Exception as error:
            log(f"Telegram gonderim hatasi: {error}")


# ------------------------------------------------------------
# ANA TARAMA
# ------------------------------------------------------------

def run_scan():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gercek emirler bu surumde desteklenmez."
        )

    log(f"MASA TARAYICI {VERSION} baslatildi.")

    state = load_state()

    # Mevcut pozisyonlari yonet.
    manage_positions(state)

    # Portfoy degerini ve muhasebeyi kontrol et.
    snapshot = portfolio_snapshot(state)

    reconciliation = reconcile_portfolio(
        state,
        snapshot
    )

    daily_change = update_daily_state(
        state,
        snapshot["equity"]
    )

    # Golge sinyalleri guncelle.
    update_shadow(state)

    shadow_stats = shadow_statistics(state)

    log("Binance Spot sembolleri aliniyor...")

    symbols = get_exchange_symbols()

    log(f"Taranacak sembol: {len(symbols)}")

    results = []
    errors = []

    def worker(symbol):
        return analyze_symbol(symbol)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=8
    ) as executor:

        futures = {
            executor.submit(worker, symbol): symbol
            for symbol in symbols
        }

        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]

            try:
                result = future.result()

                if result.get("reason", "").startswith(
                    (
                        "ValueError:",
                        "RuntimeError:",
                        "HTTPError:",
                        "URLError:",
                    )
                ):
                    errors.append({
                        "symbol": symbol,
                        "reason": result["reason"],
                    })
                else:
                    results.append(result)

            except Exception as error:
                errors.append({
                    "symbol": symbol,
                    "reason": f"{type(error).__name__}: {error}",
                })

    approved = sorted(
        [
            item for item in results
            if item["approved"]
        ],
        key=lambda item: item["score"],
        reverse=True
    )

    # Yeni islem acmadan once korumalar.
    can_open = (
        reconciliation["ok"]
        and not state["daily"].get("locked", False)
    )

    if not reconciliation["ok"]:
        log(
            "PORTFOY MUTABAKATI BASARISIZ. "
            "Yeni sanal pozisyon acilmayacak."
        )

    if state["daily"].get("locked", False):
        log(
            "GUNLUK ZARAR KILIDI AKTIF. "
            "Yeni pozisyon acilmayacak."
        )

    opened = 0

    if can_open:
        for signal in approved:
            if len(state["positions"]) >= MAX_OPEN_POSITIONS:
                break

            if open_position(state, signal):
                opened += 1
                add_shadow_signal(state, signal)

    log(f"Yeni acilan sanal pozisyon: {opened}")

    # Yeni pozisyon acildiysa portfoyu tekrar hesapla.
    snapshot = portfolio_snapshot(state)

    reconciliation = reconcile_portfolio(
        state,
        snapshot
    )

    daily_change = update_daily_state(
        state,
        snapshot["equity"]
    )

    shadow_stats = shadow_statistics(state)

    report = build_report(
        state,
        results,
        errors,
        snapshot,
        reconciliation,
        daily_change,
        shadow_stats
    )

    print("\n" + report)

    telegram_send(report)

    save_state(state)


# ------------------------------------------------------------
# BASLANGIC
# ------------------------------------------------------------

if __name__ == "__main__":
    try:
        run_scan()

    except Exception as error:
        message = (
            f"MASA TARAYICI {VERSION} KRITIK HATA\n"
            f"{type(error).__name__}: {error}\n"
            "Gercek emir gonderimi kapali."
        )

        log(message)
        telegram_send(message)
        raise
