import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# =========================================================
# MASA TARAYICI 8.4
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# GERCEK EMIRLER KAPALI
# =========================================================

VERSION = "8.4"

BASE_URLS = [
    "https://data-api.binance.vision",
    "https://api.binance.com",
]

STATE_FILE = "paper_state.json"

REAL_ORDERS_ENABLED = False

STARTING_BALANCE = 100.0
MAX_POSITIONS = 5
MAX_TRADE_AMOUNT = 20.0
RISK_PER_TRADE = 0.01
DAILY_LOSS_LIMIT = 3.0

FEE_RATE = 0.001
SLIPPAGE_RATE = 0.0005

SCAN_LIMIT = 120
THREADS = 8

DAILY_WEIGHT = 0.30
FOUR_HOUR_WEIGHT = 0.50
WEEKLY_WEIGHT = 0.20

DAILY_MIN_SCORE = 50
FOUR_HOUR_MIN_SCORE = 58
WEEKLY_MIN_SCORE = 25
COMBINED_MIN_SCORE = 72

MIN_VOLUME_RATIO = 0.90
RSI_MIN = 44
RSI_MAX = 68

MAX_DAILY_ATR = 7.5
MAX_4H_ATR = 4.5
MAX_EMA_EXTENSION = 3.5
MIN_NET_RR = 1.20

STOP_ATR_MULTIPLIER = 1.5
TARGET_ATR_MULTIPLIER = 2.2

PROFIT_LOCK_1 = 1.2
PROFIT_LOCK_2 = 2.0
TRAILING_START = 3.0

REENTRY_HOURS = 12

SHADOW_HORIZONS = {
    "4h": 4,
    "12h": 12,
    "24h": 24,
}

SHADOW_MAX_RECORDS = 3000

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD", "USDP",
    "DAI", "USDE", "USDS", "PYUSD", "EURC", "USTC",
    "BFUSD", "USDD", "FRAX", "LUSD", "GUSD", "RLUSD",
    "USD1", "XUSD",
}

LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")


# =========================================================
# GENEL YARDIMCILAR
# =========================================================

def now_utc():
    return datetime.now(timezone.utc)


def now_iso():
    return now_utc().isoformat()


def parse_time(value):
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def safe_float(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except Exception:
        return default


def clamp(value, low, high):
    return max(low, min(high, value))


def request_json(path, params=None, timeout=15):
    query = urllib.parse.urlencode(params or {})
    last_error = None

    for base in BASE_URLS:
        url = base + path
        if query:
            url += "?" + query

        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "MasaTarayici/8.4"}
                )

                with urllib.request.urlopen(req, timeout=timeout) as response:
                    return json.loads(response.read().decode("utf-8"))

            except Exception as exc:
                last_error = exc
                time.sleep(0.5 * (attempt + 1))

    raise RuntimeError(str(last_error))


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        print(message)
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": "true",
    }).encode()

    try:
        req = urllib.request.Request(url, data=payload)
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as exc:
        print("Telegram gönderim hatası:", exc)
        print(message)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {
            "version": VERSION,
            "starting_balance": STARTING_BALANCE,
            "cash": STARTING_BALANCE,
            "positions": {},
            "closed_trades": [],
            "shadow": [],
            "ledger": [],
            "last_entries": {},
            "daily": {
                "date": now_utc().date().isoformat(),
                "start_equity": STARTING_BALANCE,
                "realized_loss": 0.0,
            },
            "accounting_baseline": None,
        }

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        state.setdefault("starting_balance", STARTING_BALANCE)
        state.setdefault("cash", STARTING_BALANCE)
        state.setdefault("positions", {})
        state.setdefault("closed_trades", [])
        state.setdefault("shadow", [])
        state.setdefault("ledger", [])
        state.setdefault("last_entries", {})
        state.setdefault("daily", {})
        state.setdefault("accounting_baseline", None)

        return state

    except Exception as exc:
        raise RuntimeError(
            "paper_state.json okunamadı. Dosya bozulmuş olabilir: " + str(exc)
        )


def save_state(state):
    state["version"] = VERSION
    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)

    os.replace(temp_file, STATE_FILE)


def ledger_add(state, event, amount, symbol=""):
    state["ledger"].append({
        "time": now_iso(),
        "event": event,
        "amount": round(amount, 8),
        "symbol": symbol,
    })

    state["ledger"] = state["ledger"][-5000:]


# =========================================================
# BINANCE VERİLERİ
# =========================================================

def get_symbols():
    data = request_json("/api/v3/ticker/24hr")

    exchange_info = request_json("/api/v3/exchangeInfo")

    allowed = set()

    for item in exchange_info.get("symbols", []):
        if item.get("status") != "TRADING":
            continue

        if item.get("quoteAsset") != "USDT":
            continue

        if item.get("isSpotTradingAllowed") is False:
            continue

        base = item.get("baseAsset", "")
        symbol = item.get("symbol", "")

        if base in EXCLUDED_BASES:
            continue

        if base.endswith(LEVERAGED_SUFFIXES):
            continue

        if not symbol.endswith("USDT"):
            continue

        allowed.add(symbol)

    candidates = []

    for item in data:
        symbol = item.get("symbol", "")

        if symbol not in allowed:
            continue

        quote_volume = safe_float(item.get("quoteVolume"))

        if quote_volume <= 0:
            continue

        candidates.append((symbol, quote_volume))

    candidates.sort(key=lambda x: x[1], reverse=True)

    return [item[0] for item in candidates[:SCAN_LIMIT]]


def get_klines(symbol, interval, limit):
    data = request_json(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        },
    )

    if not isinstance(data, list):
        raise RuntimeError("Kline verisi liste değil")

    if len(data) < min(30, limit // 2):
        raise RuntimeError(
            f"{interval} yetersiz mum: {len(data)}/{limit}"
        )

    candles = []

    for item in data:
        candles.append({
            "time": int(item[0]),
            "open": safe_float(item[1]),
            "high": safe_float(item[2]),
            "low": safe_float(item[3]),
            "close": safe_float(item[4]),
            "volume": safe_float(item[5]),
        })

    return candles


def fetch_market_data(symbol):
    result = {
        "symbol": symbol,
        "daily": None,
        "four_hour": None,
        "weekly": None,
        "price": 0.0,
        "error": None,
    }

    try:
        result["daily"] = get_klines(symbol, "1d", 60)
        result["price"] = result["daily"][-1]["close"]
    except Exception as exc:
        result["error"] = "1d: " + str(exc)
        return result

    try:
        result["four_hour"] = get_klines(symbol, "4h", 60)
    except Exception as exc:
        result["error"] = "4h: " + str(exc)
        return result

    try:
        result["weekly"] = get_klines(symbol, "1w", 30)
    except Exception:
        result["weekly"] = None

    return result


# =========================================================
# TEKNİK HESAPLAMALAR
# =========================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = value * multiplier + result * (1 - multiplier)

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

    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        average_gain = (
            average_gain * (period - 1) + gains[i]
        ) / period

        average_loss = (
            average_loss * (period - 1) + losses[i]
        ) / period

    if average_loss == 0:
        return 100.0

    rs = average_gain / average_loss
    return 100 - (100 / (1 + rs))


def calculate_atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]

        tr = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        )

        ranges.append(tr)

    return sum(ranges[-period:]) / period


def volume_ratio(candles):
    if len(candles) < 21:
        return 0.0

    previous = candles[-21:-1]
    average = sum(x["volume"] for x in previous) / len(previous)

    if average <= 0:
        return 0.0

    return candles[-1]["volume"] / average


def calculate_score(candles):
    if not candles or len(candles) < 30:
        raise ValueError("Puanlama için yeterli mum yok")

    closes = [x["close"] for x in candles]
    current = closes[-1]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)
    vol_ratio = volume_ratio(candles)

    if not ema20 or not ema50 or not atr or current <= 0:
        raise ValueError("Teknik veri hesaplanamadı")

    atr_percent = atr / current * 100
    extension = (current / ema20 - 1) * 100

    score = 0

    if current > ema20:
        score += 20

    if ema20 > ema50:
        score += 20

    if closes[-1] > closes[-2]:
        score += 10

    if closes[-1] > closes[-4]:
        score += 10

    if 45 <= rsi <= 65:
        score += 15
    elif 40 <= rsi <= 70:
        score += 8

    if vol_ratio >= 1.5:
        score += 15
    elif vol_ratio >= 1.0:
        score += 10
    elif vol_ratio >= 0.9:
        score += 5

    if atr_percent <= 3:
        score += 10
    elif atr_percent <= 5:
        score += 5

    return {
        "score": int(clamp(score, 0, 100)),
        "rsi": round(rsi, 2),
        "atr": atr,
        "atr_percent": round(atr_percent, 2),
        "volume_ratio": round(vol_ratio, 2),
        "ema20": ema20,
        "ema50": ema50,
        "extension": round(extension, 2),
        "price": current,
    }


# =========================================================
# GÖLGE ANALİZ
# =========================================================

def update_shadow(state, market_cache):
    now = now_utc()
    records = state["shadow"]

    for record in records:
        if record.get("completed"):
            continue

        symbol = record["symbol"]
        market = market_cache.get(symbol)

        if not market or not market.get("daily"):
            continue

        price = market["price"]

        if price <= 0:
            continue

        created = parse_time(record["created"])

        if not created:
            continue

        elapsed_hours = (now - created).total_seconds() / 3600

        for horizon, hours in SHADOW_HORIZONS.items():
            if horizon in record["results"]:
                continue

            if elapsed_hours < hours:
                continue

            change = (price / record["entry_price"] - 1) * 100

            record["results"][horizon] = {
                "completed": now_iso(),
                "price": price,
                "change_percent": round(change, 4),
                "win": change > 0,
            }

    records[:] = records[-SHADOW_MAX_RECORDS:]


def add_shadow_record(state, symbol, price, score):
    if price <= 0:
        return

    records = state["shadow"]

    if any(
        x["symbol"] == symbol
        and not x.get("completed")
        and x.get("score", 0) == score
        for x in records[-100:]
    ):
        return

    records.append({
        "symbol": symbol,
        "created": now_iso(),
        "entry_price": price,
        "score": score,
        "results": {},
    })

    records[:] = records[-SHADOW_MAX_RECORDS:]


def shadow_statistics(state):
    output = {}

    for horizon in SHADOW_HORIZONS:
        completed = [
            x["results"][horizon]
            for x in state["shadow"]
            if horizon in x.get("results", {})
        ]

        count = len(completed)

        if count == 0:
            output[horizon] = {
                "count": 0,
                "win_rate": 0,
                "average": 0,
            }
            continue

        wins = sum(1 for x in completed if x["win"])
        average = sum(
            x["change_percent"] for x in completed
        ) / count

        output[horizon] = {
            "count": count,
            "win_rate": wins / count * 100,
            "average": average,
        }

    return output


# =========================================================
# SANAL PORTFÖY VE MUHASEBE
# =========================================================

def position_value(position, price):
    quantity = safe_float(position.get("quantity"))
    return quantity * price


def calculate_equity(state, prices):
    total = safe_float(state["cash"])

    for symbol, position in state["positions"].items():
        price = prices.get(symbol, position["entry_price"])
        total += position_value(position, price)

    return total


def initialize_daily(state, prices):
    today = now_utc().date().isoformat()
    daily = state["daily"]

    if daily.get("date") != today:
        equity = calculate_equity(state, prices)

        state["daily"] = {
            "date": today,
            "start_equity": equity,
            "realized_loss": 0.0,
        }


def can_open_position(state, symbol):
    if REAL_ORDERS_ENABLED:
        return False

    if symbol in state["positions"]:
        return False

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    last_entry = parse_time(
        state["last_entries"].get(symbol, "")
    )

    if last_entry:
        elapsed = (
            now_utc() - last_entry
        ).total_seconds() / 3600

        if elapsed < REENTRY_HOURS:
            return False

    daily = state["daily"]

    if safe_float(daily.get("realized_loss")) >= DAILY_LOSS_LIMIT:
        return False

    return True


def open_position(state, signal):
    symbol = signal["symbol"]
    price = signal["price"]
    atr = signal["atr"]

    if not can_open_position(state, symbol):
        return False

    equity = safe_float(state["cash"])

    if equity <= 0:
        return False

    amount = min(
        MAX_TRADE_AMOUNT,
        equity * RISK_PER_TRADE * 10,
        safe_float(state["cash"]),
    )

    if amount < 1:
        return False

    execution_price = price * (1 + SLIPPAGE_RATE)
    quantity = amount / execution_price

    fee = amount * FEE_RATE
    total_cost = amount + fee

    if total_cost > state["cash"]:
        amount = state["cash"] / (1 + FEE_RATE)
        quantity = amount / execution_price
        fee = amount * FEE_RATE
        total_cost = amount + fee

    if amount <= 0:
        return False

    state["cash"] -= total_cost

    stop_price = execution_price - atr * STOP_ATR_MULTIPLIER
    target_price = execution_price + atr * TARGET_ATR_MULTIPLIER

    state["positions"][symbol] = {
        "symbol": symbol,
        "created": now_iso(),
        "entry_price": execution_price,
        "quantity": quantity,
        "cost": total_cost,
        "entry_fee": fee,
        "stop_price": stop_price,
        "target_price": target_price,
        "highest_price": execution_price,
        "score": signal["score"],
        "trailing": False,
    }

    state["last_entries"][symbol] = now_iso()

    ledger_add(state, "BUY", -total_cost, symbol)

    return True


def close_position(state, symbol, price, reason):
    position = state["positions"].get(symbol)

    if not position or price <= 0:
        return False

    execution_price = price * (1 - SLIPPAGE_RATE)
    quantity = safe_float(position["quantity"])

    gross_value = quantity * execution_price
    exit_fee = gross_value * FEE_RATE
    net_value = gross_value - exit_fee

    total_cost = safe_float(position["cost"])
    pnl = net_value - total_cost

    state["cash"] += net_value

    trade = {
        "symbol": symbol,
        "opened": position["created"],
        "closed": now_iso(),
        "entry_price": position["entry_price"],
        "exit_price": execution_price,
        "quantity": quantity,
        "cost": total_cost,
        "net_value": net_value,
        "pnl": pnl,
        "pnl_percent": (
            pnl / total_cost * 100 if total_cost else 0
        ),
        "reason": reason,
    }

    state["closed_trades"].append(trade)
    state["closed_trades"] = state["closed_trades"][-1000:]

    if pnl < 0:
        state["daily"]["realized_loss"] = (
            safe_float(state["daily"].get("realized_loss"))
            + abs(pnl)
        )

    ledger_add(state, "SELL", net_value, symbol)
    ledger_add(state, "REALIZED_PNL", pnl, symbol)

    del state["positions"][symbol]

    return True


def manage_positions(state, prices):
    closed = []

    for symbol, position in list(state["positions"].items()):
        price = prices.get(symbol)

        if not price or price <= 0:
            continue

        entry = position["entry_price"]

        change = (price / entry - 1) * 100

        position["highest_price"] = max(
            position.get("highest_price", entry),
            price,
        )

        if change >= TRAILING_START:
            position["trailing"] = True

        stop = position["stop_price"]
        target = position["target_price"]

        if change >= PROFIT_LOCK_2:
            stop = max(stop, entry * 1.01)

        elif change >= PROFIT_LOCK_1:
            stop = max(stop, entry * 1.002)

        if position.get("trailing"):
            trailing_stop = position["highest_price"] * 0.975
            stop = max(stop, trailing_stop)

        position["stop_price"] = stop

        if price <= stop:
            reason = "ZARAR KES / KÂR KORUMA"

        elif price >= target:
            reason = "HEDEF"

        else:
            continue

        if close_position(state, symbol, price, reason):
            closed.append((symbol, reason, change))

    return closed


# =========================================================
# SİNYAL ANALİZİ
# =========================================================

def analyze_market(market):
    symbol = market["symbol"]

    daily = calculate_score(market["daily"])
    four_hour = calculate_score(market["four_hour"])

    weekly = None

    if market.get("weekly") and len(market["weekly"]) >= 20:
        weekly = calculate_score(market["weekly"])

    weights = {
        "daily": DAILY_WEIGHT,
        "four_hour": FOUR_HOUR_WEIGHT,
        "weekly": WEEKLY_WEIGHT,
    }

    if weekly is None:
        weights["weekly"] = 0

        total = weights["daily"] + weights["four_hour"]

        weights["daily"] /= total
        weights["four_hour"] /= total

    combined = (
        daily["score"] * weights["daily"]
        + four_hour["score"] * weights["four_hour"]
    )

    if weekly:
        combined += weekly["score"] * weights["weekly"]

    combined = round(combined, 2)

    signal = {
        "symbol": symbol,
        "price": market["price"],
        "daily": daily,
        "four_hour": four_hour,
        "weekly": weekly,
        "score": combined,
        "atr": four_hour["atr"],
        "reasons": [],
    }

    if daily["score"] < DAILY_MIN_SCORE:
        signal["reasons"].append("Günlük puan düşük")

    if four_hour["score"] < FOUR_HOUR_MIN_SCORE:
        signal["reasons"].append("4 saatlik puan düşük")

    if weekly and weekly["score"] < WEEKLY_MIN_SCORE:
        signal["reasons"].append("Haftalık puan düşük")

    if combined < COMBINED_MIN_SCORE:
        signal["reasons"].append("Birleşik puan düşük")

    if not RSI_MIN <= four_hour["rsi"] <= RSI_MAX:
        signal["reasons"].append("RSI filtresi")

    if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
        signal["reasons"].append("Hacim yetersiz")

    if daily["atr_percent"] > MAX_DAILY_ATR:
        signal["reasons"].append("Günlük volatilite yüksek")

    if four_hour["atr_percent"] > MAX_4H_ATR:
        signal["reasons"].append("4 saatlik volatilite yüksek")

    if four_hour["extension"] > MAX_EMA_EXTENSION:
        signal["reasons"].append("EMA uzaklığı yüksek")

    stop_distance = four_hour["atr"] * STOP_ATR_MULTIPLIER
    target_distance = four_hour["atr"] * TARGET_ATR_MULTIPLIER

    if stop_distance <= 0:
        signal["reasons"].append("Risk hesabı yapılamadı")
    else:
        reward = target_distance - market["price"] * (
            FEE_RATE * 2 + SLIPPAGE_RATE * 2
        )

        risk = stop_distance + market["price"] * (
            FEE_RATE * 2 + SLIPPAGE_RATE * 2
        )

        net_rr = reward / risk if risk > 0 else 0

        signal["net_rr"] = round(net_rr, 2)

        if net_rr < MIN_NET_RR:
            signal["reasons"].append("Net ödül/risk yetersiz")

    signal["approved"] = len(signal["reasons"]) == 0

    return signal


# =========================================================
# RAPORLAMA
# =========================================================

def portfolio_statistics(state, prices):
    equity = calculate_equity(state, prices)
    starting = safe_float(state["starting_balance"])

    closed = state["closed_trades"]

    wins = [x for x in closed if x["pnl"] > 0]
    losses = [x for x in closed if x["pnl"] < 0]

    gross_profit = sum(x["pnl"] for x in wins)
    gross_loss = abs(sum(x["pnl"] for x in losses))

    profit_factor = (
        gross_profit / gross_loss if gross_loss > 0 else 0
    )

    return {
        "equity": equity,
        "cash": state["cash"],
        "total_pnl": equity - starting,
        "closed_count": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (
            len(wins) / len(closed) * 100 if closed else 0
        ),
        "profit_factor": profit_factor,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }


def accounting_report(state, stats):
    baseline = state.get("accounting_baseline")

    if baseline is None:
        baseline = {
            "equity": stats["equity"],
            "time": now_iso(),
        }

        state["accounting_baseline"] = baseline

    ledger_net = sum(
        safe_float(x.get("amount"))
        for x in state["ledger"]
    )

    initial = safe_float(state["starting_balance"])
    ledger_equity = initial + ledger_net

    discrepancy = stats["equity"] - ledger_equity

    return {
        "ledger_net": ledger_net,
        "ledger_equity": ledger_equity,
        "discrepancy": discrepancy,
        "baseline": baseline,
    }


def build_report(
    state,
    symbols,
    analyzed,
    errors,
    signals,
    prices,
    closed,
):
    stats = portfolio_statistics(state, prices)
    accounting = accounting_report(state, stats)
    shadow = shadow_statistics(state)

    approved = [x for x in signals if x["approved"]]

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {now_utc().strftime('%Y-%m-%d %H:%M UTC')}",
        "API: Binance Spot",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "Sanal portföy ve gölge analiz kullanılır.",
        "--------------------------------",
        f"Taranan: {len(symbols)}",
        f"Analiz edilen: {analyzed}",
        f"Veri hatası: {errors}",
        f"Birleşik AL adayı: {len(approved)}",
        f"Açık sanal pozisyon: {len(state['positions'])}",
        "--------------------------------",
        "SANAL PORTFÖY",
        f"Başlangıç: {stats['equity'] - stats['total_pnl']:.2f} TL",
        f"Nakit: {stats['cash']:.2f} TL",
        f"Toplam değer: {stats['equity']:.2f} TL",
        f"Toplam sonuç: {stats['total_pnl']:+.2f} TL",
        f"Kapanan işlem: {stats['closed_count']}",
        f"Kazanan: {stats['wins']} | Kaybeden: {stats['losses']}",
        f"Başarı oranı: %{stats['win_rate']:.1f}",
        f"Profit Factor: {stats['profit_factor']:.3f}",
        "--------------------------------",
        "MUHASEBE KONTROLÜ",
        f"Kasa hareketleri neti: {accounting['ledger_net']:+.2f} TL",
        f"Kasa defteri değeri: {accounting['ledger_equity']:.2f} TL",
        f"Portföy-defter farkı: {accounting['discrepancy']:+.4f} TL",
        "--------------------------------",
        "GÖLGE ANALİZ",
    ]

    for horizon in ("4h", "12h", "24h"):
        item = shadow[horizon]

        lines.append(
            f"{horizon}: {item['count']} ölçüm | "
            f"%{item['win_rate']:.1f} başarı | "
            f"Ortalama {item['average']:+.2f}%"
        )

    lines.extend([
        "--------------------------------",
        "AÇIK POZİSYONLAR",
    ])

    if not state["positions"]:
        lines.append("Açık pozisyon yok.")

    for symbol, position in state["positions"].items():
        price = prices.get(symbol, position["entry_price"])
        change = (price / position["entry_price"] - 1) * 100

        lines.append(
            f"{symbol}: {change:+.2f}% | "
            f"Giriş {position['entry_price']:.8g} | "
            f"Anlık {price:.8g}"
        )

    lines.extend([
        "--------------------------------",
        "YENİ AL ADAYLARI",
    ])

    if not approved:
        lines.append("Onaylanan yeni AL adayı yok.")

    for signal in sorted(
        approved,
        key=lambda x: x["score"],
        reverse=True
    )[:10]:
        lines.append(
            f"{signal['symbol']} | Puan {signal['score']:.1f} | "
            f"Fiyat {signal['price']:.8g} | "
            f"Net R/R {signal.get('net_rr', 0):.2f}"
        )

    lines.extend([
        "--------------------------------",
        "KAPANAN İŞLEMLER",
    ])

    if not closed:
        lines.append("Bu taramada kapanan pozisyon yok.")

    for symbol, reason, change in closed:
        lines.append(
            f"{symbol}: {reason} | Fiyat değişimi {change:+.2f}%"
        )

    lines.extend([
        "--------------------------------",
        "ÖNEMLİ",
        "Sinyal puanı kazanç olasılığı değildir.",
        "Sanal işlemler gerçek piyasa getirisi garantilemez.",
        "Gerçek emir gönderimi kapalıdır.",
    ])

    return "\n".join(lines)


# =========================================================
# ANA TARAMA
# =========================================================

def main():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Güvenlik kilidi: Bu sürüm gerçek emir gönderemez."
        )

    state = load_state()

    print("Sembol listesi alınıyor...")

    symbols = get_symbols()

    print(f"{len(symbols)} sembol taranacak.")

    market_cache = {}
    errors = 0

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=THREADS
    ) as executor:

        futures = {
            executor.submit(fetch_market_data, symbol): symbol
            for symbol in symbols
        }

        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]

            try:
                result = future.result()

                if result.get("error"):
                    errors += 1
                    print(symbol, result["error"])
                    continue

                market_cache[symbol] = result

            except Exception as exc:
                errors += 1
                print(symbol, str(exc))

    prices = {
        symbol: market["price"]
        for symbol, market in market_cache.items()
    }

    initialize_daily(state, prices)

    closed = manage_positions(state, prices)

    update_shadow(state, market_cache)

    signals = []
    analyzed = 0

    rejection_counts = {}

    for symbol, market in market_cache.items():
        try:
            signal = analyze_market(market)
            analyzed += 1
            signals.append(signal)

            add_shadow_record(
                state,
                symbol,
                market["price"],
                signal["score"],
            )

            if not signal["approved"]:
                for reason in signal["reasons"]:
                    rejection_counts[reason] = (
                        rejection_counts.get(reason, 0) + 1
                    )

        except Exception as exc:
            errors += 1
            print(symbol, "Analiz hatası:", str(exc))

    approved = sorted(
        [x for x in signals if x["approved"]],
        key=lambda x: x["score"],
        reverse=True,
    )

    new_positions = []

    for signal in approved:
        if len(state["positions"]) >= MAX_POSITIONS:
            break

        if open_position(state, signal):
            new_positions.append(signal["symbol"])

    save_state(state)

    report = build_report(
        state=state,
        symbols=symbols,
        analyzed=analyzed,
        errors=errors,
        signals=signals,
        prices=prices,
        closed=closed,
    )

    if rejection_counts:
        report += "\n--------------------------------\n"
        report += "EN ÇOK RET NEDENLERİ\n"

        for reason, count in sorted(
            rejection_counts.items(),
            key=lambda x: x[1],
            reverse=True,
        )[:10]:
            report += f"{reason}: {count}\n"

    if new_positions:
        report += "\n--------------------------------\n"
        report += "YENİ SANAL İŞLEMLER\n"

        for symbol in new_positions:
            report += f"{symbol}\n"

    print(report)
    send_telegram(report)


if __name__ == "__main__":
    main()
