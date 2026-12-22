# MASA TARAYICI 8.5
# BINANCE SPOT | SANAL ISLEM | GOLGE SINYAL TAKIBI
# GERCEK EMIRLER KAPALI

import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

VERSION = "8.5"

BASE_URL = "https://data-api.binance.vision"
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

SHADOW_MAX_RECORDS = 1000
MAX_CLOSED_TRADES = 1000

REAL_ORDERS_ENABLED = False

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD", "USDP",
    "DAI", "USDE", "USDS", "PYUSD", "EURC", "USTC",
    "BFUSD", "USDD", "FRAX", "LUSD", "GUSD", "RLUSD",
    "USD1", "XUSD"
}

EXCLUDED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

HEADERS = {
    "User-Agent": "Mozilla/5.0 MASA-Tarayıcı/8.5"
}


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


def api_get(path, params=None, timeout=15):
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)

    request = urllib.request.Request(url, headers=HEADERS)

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def default_state():
    return {
        "version": VERSION,
        "created": timestamp(),
        "updated": timestamp(),
        "initial_balance": STARTING_BALANCE,
        "cash": STARTING_BALANCE,
        "positions": {},
        "closed_trades": [],
        "shadow": [],
        "daily": {
            "date": now_utc().strftime("%Y-%m-%d"),
            "start_equity": STARTING_BALANCE,
            "loss_locked": False,
        },
        "ledger": {
            "deposits": 0.0,
            "withdrawals": 0.0,
            "realized_pnl": 0.0,
            "fees": 0.0,
            "slippage": 0.0,
        },
    }


def normalize_positions(raw):
    result = {}

    if isinstance(raw, dict):
        iterator = raw.items()
    elif isinstance(raw, list):
        iterator = []
        for index, item in enumerate(raw):
            if isinstance(item, dict):
                symbol = item.get("symbol") or f"UNKNOWN_{index}"
                iterator.append((symbol, item))
    else:
        iterator = []

    for symbol, position in iterator:
        if not isinstance(position, dict):
            continue

        symbol = str(position.get("symbol") or symbol)

        entry = safe_float(
            position.get("entry_price", position.get("entry", 0))
        )
        quantity = safe_float(
            position.get("quantity", position.get("qty", 0))
        )
        cost = safe_float(
            position.get("cost", position.get("invested", entry * quantity))
        )

        if entry <= 0 or quantity <= 0:
            continue

        result[symbol] = {
            "symbol": symbol,
            "entry_price": entry,
            "quantity": quantity,
            "cost": cost,
            "created": position.get("created", timestamp()),
            "entry_fee": safe_float(position.get("entry_fee", 0)),
            "entry_slippage": safe_float(
                position.get("entry_slippage", 0)
            ),
            "score": safe_float(position.get("score", 0)),
            "stop_price": safe_float(position.get("stop_price", 0)),
            "target_price": safe_float(position.get("target_price", 0)),
        }

    return result


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            raw = json.load(file)
    except Exception:
        print("UYARI: Durum dosyası okunamadı. Yeni durum oluşturuluyor.")
        return default_state()

    state = default_state()
    state.update(raw)

    state["positions"] = normalize_positions(
        raw.get("positions", {})
    )

    state["closed_trades"] = (
        raw.get("closed_trades", [])
        if isinstance(raw.get("closed_trades", []), list)
        else []
    )

    state["shadow"] = (
        raw.get("shadow", [])
        if isinstance(raw.get("shadow", []), list)
        else []
    )

    state["ledger"] = default_state()["ledger"]
    state["ledger"].update(
        raw.get("ledger", {})
        if isinstance(raw.get("ledger"), dict)
        else {}
    )

    state["daily"] = default_state()["daily"]
    state["daily"].update(
        raw.get("daily", {})
        if isinstance(raw.get("daily"), dict)
        else {}
    )

    state["cash"] = safe_float(
        raw.get("cash", STARTING_BALANCE),
        STARTING_BALANCE
    )

    state["initial_balance"] = safe_float(
        raw.get("initial_balance", STARTING_BALANCE),
        STARTING_BALANCE
    )

    return state


def save_state(state):
    state["version"] = VERSION
    state["updated"] = timestamp()

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temporary, STATE_FILE)


def parse_symbol(symbol):
    if not symbol.endswith("USDT"):
        return None

    base = symbol[:-4]

    if not base or base in EXCLUDED_BASES:
        return None

    if base.endswith(EXCLUDED_SUFFIXES):
        return None

    return base


def get_symbols():
    data = api_get("/api/v3/exchangeInfo")

    symbols = []

    for item in data.get("symbols", []):
        if item.get("status") != "TRADING":
            continue

        if item.get("quoteAsset") != "USDT":
            continue

        if item.get("isSpotTradingAllowed") is False:
            continue

        symbol = item.get("symbol", "")

        if parse_symbol(symbol):
            symbols.append(symbol)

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

    candles = []

    for row in data:
        candles.append({
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5]),
        })

    return candles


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
        return None

    gains = []
    losses = []

    for index in range(1, len(values)):
        change = values[index] - values[index - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for index in range(period, len(gains)):
        avg_gain = (
            avg_gain * (period - 1) + gains[index]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[index]
        ) / period

    if avg_loss == 0:
        return 100.0

    relative_strength = avg_gain / avg_loss

    return 100 - (100 / (1 + relative_strength))


def calculate_atr(candles, period=14):
    if len(candles) <= period:
        return None

    ranges = []

    for index in range(1, len(candles)):
        current = candles[index]
        previous = candles[index - 1]

        true_range = max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        )

        ranges.append(true_range)

    return sum(ranges[-period:]) / period


def analyze_timeframe(candles):
    if len(candles) < 35:
        raise ValueError(
            f"Yetersiz mum: {len(candles)}/35"
        )

    closes = [candle["close"] for candle in candles]
    volumes = [candle["volume"] for candle in candles]

    price = closes[-1]
    fast_ema = ema(closes, 20)
    slow_ema = ema(closes, 34)
    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)

    if not all([price, fast_ema, slow_ema, rsi, atr]):
        raise ValueError("Teknik veri hesaplanamadı")

    atr_percent = atr / price * 100

    average_volume = (
        sum(volumes[-21:-1]) / 20
        if len(volumes) >= 21
        else 0
    )

    volume_ratio = (
        volumes[-1] / average_volume
        if average_volume > 0
        else 0
    )

    momentum = (
        (closes[-1] / closes[-6]) - 1
    ) * 100 if closes[-6] else 0

    score = 50.0

    if price > fast_ema:
        score += 12

    if fast_ema > slow_ema:
        score += 12

    if momentum > 0:
        score += min(momentum * 3, 12)
    else:
        score += max(momentum * 2, -15)

    if 48 <= rsi <= 65:
        score += 10
    elif 44 <= rsi <= 68:
        score += 5
    elif rsi > 75:
        score -= 12
    elif rsi < 35:
        score -= 8

    if volume_ratio >= 1.5:
        score += 8
    elif volume_ratio >= 1.0:
        score += 5
    elif volume_ratio < 0.7:
        score -= 8

    return {
        "score": round(clamp(score, 0, 100), 2),
        "price": price,
        "rsi": rsi,
        "atr_percent": atr_percent,
        "volume_ratio": volume_ratio,
        "ema20": fast_ema,
        "ema34": slow_ema,
        "momentum": momentum,
    }


def calculate_combined(daily, four_hour, weekly):
    if weekly is None:
        total_weight = DAILY_WEIGHT + FOUR_HOUR_WEIGHT

        score = (
            daily["score"] * DAILY_WEIGHT
            + four_hour["score"] * FOUR_HOUR_WEIGHT
        ) / total_weight
    else:
        score = (
            daily["score"] * DAILY_WEIGHT
            + four_hour["score"] * FOUR_HOUR_WEIGHT
            + weekly["score"] * WEEKLY_WEIGHT
        )

    return round(score, 2)


def analyze_symbol(symbol):
    daily_candles = get_klines(symbol, "1d", 80)
    four_hour_candles = get_klines(symbol, "4h", 80)

    try:
        weekly_candles = get_klines(symbol, "1w", 40)
        weekly = (
            analyze_timeframe(weekly_candles)
            if len(weekly_candles) >= 20
            else None
        )
    except Exception:
        weekly = None

    daily = analyze_timeframe(daily_candles)
    four_hour = analyze_timeframe(four_hour_candles)

    combined = calculate_combined(
        daily,
        four_hour,
        weekly
    )

    reasons = []

    if daily["score"] < MIN_DAILY_SCORE:
        reasons.append("Günlük puan yetersiz")

    if four_hour["score"] < MIN_4H_SCORE:
        reasons.append("4 saatlik puan yetersiz")

    if weekly is not None and weekly["score"] < MIN_WEEKLY_SCORE:
        reasons.append("Haftalık puan yetersiz")

    if not RSI_MIN <= four_hour["rsi"] <= RSI_MAX:
        reasons.append("RSI filtresi")

    if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
        reasons.append("Hacim filtresi")

    if daily["atr_percent"] > MAX_DAILY_ATR:
        reasons.append("Günlük oynaklık sınırı")

    if four_hour["atr_percent"] > MAX_4H_ATR:
        reasons.append("4 saatlik oynaklık sınırı")

    extension = (
        four_hour["price"] / four_hour["ema20"] - 1
    ) * 100

    if extension > MAX_EMA_EXTENSION:
        reasons.append("EMA20 uzama sınırı")

    if combined < MIN_COMBINED_SCORE:
        reasons.append("Birleşik puan yetersiz")

    return {
        "symbol": symbol,
        "price": four_hour["price"],
        "daily": daily,
        "four_hour": four_hour,
        "weekly": weekly,
        "combined": combined,
        "approved": not reasons,
        "reasons": reasons,
    }


def market_price(symbol):
    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": symbol}
    )

    return safe_float(data.get("price"))


def get_equity(state, prices=None):
    prices = prices or {}
    equity = safe_float(state["cash"])

    for symbol, position in state["positions"].items():
        price = prices.get(symbol)

        if price is None:
            try:
                price = market_price(symbol)
            except Exception:
                price = position["entry_price"]

        equity += position["quantity"] * price

    return equity


def reset_daily_if_needed(state):
    today = now_utc().strftime("%Y-%m-%d")

    if state["daily"].get("date") != today:
        equity = get_equity(state)

        state["daily"] = {
            "date": today,
            "start_equity": equity,
            "loss_locked": False,
        }


def check_daily_lock(state):
    start_equity = safe_float(
        state["daily"].get("start_equity", STARTING_BALANCE)
    )

    if start_equity <= 0:
        return

    equity = get_equity(state)

    loss_percent = (
        (equity - start_equity) / start_equity
    ) * 100

    if loss_percent <= -(DAILY_LOSS_LIMIT * 100):
        state["daily"]["loss_locked"] = True


def calculate_position_size(state, price, stop_price):
    equity = get_equity(state)

    risk_amount = equity * RISK_PER_TRADE
    risk_per_unit = price - stop_price

    if risk_per_unit <= 0:
        return 0

    quantity_by_risk = risk_amount / risk_per_unit
    quantity_by_cap = MAX_TRADE_AMOUNT / price

    quantity = min(quantity_by_risk, quantity_by_cap)

    return max(0, quantity)


def open_position(state, analysis):
    symbol = analysis["symbol"]

    if symbol in state["positions"]:
        return False

    if len(state["positions"]) >= MAX_OPEN_POSITIONS:
        return False

    if state["daily"].get("loss_locked"):
        return False

    price = analysis["price"]

    atr_percent = analysis["four_hour"]["atr_percent"]

    stop_price = price * (
        1 - max(atr_percent * 1.5, 1.5) / 100
    )

    target_price = price * (
        1 + max(atr_percent * 2.0, 2.0) / 100
    )

    gross_quantity = calculate_position_size(
        state,
        price,
        stop_price
    )

    if gross_quantity <= 0:
        return False

    execution_price = price * (1 + SLIPPAGE_RATE)

    gross_cost = gross_quantity * execution_price
    fee = gross_cost * FEE_RATE
    total_cost = gross_cost + fee

    if total_cost > state["cash"]:
        gross_quantity = (
            state["cash"] / (execution_price * (1 + FEE_RATE))
        )

        gross_cost = gross_quantity * execution_price
        fee = gross_cost * FEE_RATE
        total_cost = gross_cost + fee

    if gross_quantity <= 0 or total_cost > state["cash"]:
        return False

    state["cash"] -= total_cost

    state["ledger"]["fees"] += fee
    state["ledger"]["slippage"] += (
        gross_quantity * (execution_price - price)
    )

    state["positions"][symbol] = {
        "symbol": symbol,
        "entry_price": execution_price,
        "quantity": gross_quantity,
        "cost": total_cost,
        "entry_fee": fee,
        "entry_slippage": gross_quantity * (execution_price - price),
        "created": timestamp(),
        "score": analysis["combined"],
        "stop_price": stop_price,
        "target_price": target_price,
    }

    return True


def close_position(state, symbol, price, reason):
    position = state["positions"].get(symbol)

    if not position or price <= 0:
        return False

    execution_price = price * (1 - SLIPPAGE_RATE)

    gross_proceeds = position["quantity"] * execution_price
    exit_fee = gross_proceeds * FEE_RATE
    net_proceeds = gross_proceeds - exit_fee

    total_cost = safe_float(position["cost"])
    realized = net_proceeds - total_cost

    state["cash"] += net_proceeds

    state["ledger"]["fees"] += exit_fee
    state["ledger"]["slippage"] += (
        position["quantity"] * (price - execution_price)
    )
    state["ledger"]["realized_pnl"] += realized

    trade = {
        "symbol": symbol,
        "created": position.get("created"),
        "closed": timestamp(),
        "entry_price": position["entry_price"],
        "exit_price": execution_price,
        "quantity": position["quantity"],
        "cost": total_cost,
        "proceeds": net_proceeds,
        "net_pnl": realized,
        "change_percent": (
            realized / total_cost * 100
            if total_cost
            else 0
        ),
        "reason": reason,
        "score": position.get("score", 0),
    }

    state["closed_trades"].append(trade)
    state["closed_trades"] = state["closed_trades"][-MAX_CLOSED_TRADES:]

    del state["positions"][symbol]

    return True


def update_positions(state):
    for symbol in list(state["positions"].keys()):
        position = state["positions"][symbol]

        try:
            price = market_price(symbol)
        except Exception:
            continue

        if price <= 0:
            continue

        stop_price = safe_float(position.get("stop_price"))
        target_price = safe_float(position.get("target_price"))

        if stop_price and price <= stop_price:
            close_position(
                state,
                symbol,
                price,
                "Zarar durdur"
            )

        elif target_price and price >= target_price:
            close_position(
                state,
                symbol,
                price,
                "Hedef"
            )


def add_shadow_signal(state, analysis):
    record = {
        "symbol": analysis["symbol"],
        "created": timestamp(),
        "created_epoch": time.time(),
        "entry_price": analysis["price"],
        "score": analysis["combined"],
        "daily_score": analysis["daily"]["score"],
        "four_hour_score": analysis["four_hour"]["score"],
        "weekly_score": (
            analysis["weekly"]["score"]
            if analysis["weekly"]
            else None
        ),
        "results": {},
    }

    for horizon in SHADOW_HORIZONS:
        record["results"][horizon] = None

    state["shadow"].append(record)
    state["shadow"] = state["shadow"][-SHADOW_MAX_RECORDS:]


def update_shadow(state):
    current_time = time.time()

    for record in state["shadow"]:
        entry = safe_float(record.get("entry_price"))

        if entry <= 0:
            continue

        elapsed = (
            current_time - safe_float(record.get("created_epoch"))
        ) / 3600

        for horizon, hours in SHADOW_HORIZONS.items():
            if record["results"].get(horizon) is not None:
                continue

            if elapsed < hours:
                continue

            try:
                price = market_price(record["symbol"])
            except Exception:
                continue

            change = (price / entry - 1) * 100

            record["results"][horizon] = {
                "price": price,
                "change_percent": change,
                "completed": timestamp(),
                "elapsed_hours": elapsed,
            }


def performance_summary(state):
    trades = state["closed_trades"]

    wins = 0
    losses = 0
    breakeven = 0
    gross_profit = 0.0
    gross_loss = 0.0

    for trade in trades:
        result = safe_float(trade.get("net_pnl"))

        if result > 0:
            wins += 1
            gross_profit += result
        elif result < 0:
            losses += 1
            gross_loss += abs(result)
        else:
            breakeven += 1

    count = len(trades)

    win_rate = wins / count * 100 if count else 0

    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0
        else 0
    )

    average = (
        sum(safe_float(t.get("net_pnl")) for t in trades) / count
        if count
        else 0
    )

    total = sum(
        safe_float(t.get("net_pnl"))
        for t in trades
    )

    return {
        "count": count,
        "wins": wins,
        "losses": losses,
        "breakeven": breakeven,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "average": average,
        "total": total,
    }


def shadow_summary(state, horizon):
    completed = []

    for record in state["shadow"]:
        result = record.get("results", {}).get(horizon)

        if isinstance(result, dict):
            completed.append(result)

    count = len(completed)

    if not count:
        return {
            "count": 0,
            "pending": sum(
                1 for record in state["shadow"]
                if record.get("results", {}).get(horizon) is None
            ),
            "success": 0,
            "average": 0,
        }

    wins = sum(
        1 for item in completed
        if safe_float(item.get("change_percent")) > 0
    )

    average = sum(
        safe_float(item.get("change_percent"))
        for item in completed
    ) / count

    pending = sum(
        1 for record in state["shadow"]
        if record.get("results", {}).get(horizon) is None
    )

    return {
        "count": count,
        "pending": pending,
        "success": wins / count * 100,
        "average": average,
    }


def score_band(score):
    score = safe_float(score)

    if score < 50:
        return "0-49"

    if score < 60:
        return "50-59"

    if score < 70:
        return "60-69"

    if score < 80:
        return "70-79"

    if score < 90:
        return "80-89"

    return "90-100"


def shadow_score_bands(state, horizon):
    groups = {}

    for record in state["shadow"]:
        result = record.get("results", {}).get(horizon)

        if not isinstance(result, dict):
            continue

        band = score_band(record.get("score"))
        groups.setdefault(band, []).append(
            safe_float(result.get("change_percent"))
        )

    lines = []

    for band in ["0-49", "50-59", "60-69", "70-79", "80-89", "90-100"]:
        values = groups.get(band, [])

        if not values:
            continue

        average = sum(values) / len(values)
        wins = sum(1 for value in values if value > 0)
        success = wins / len(values) * 100

        lines.append(
            f"{band}: {len(values)} ölçüm | "
            f"Başarı %{success:.1f} | Ortalama {average:+.2f}%"
        )

    return lines


def portfolio_reconciliation(state, prices):
    cash = safe_float(state["cash"])

    open_market_value = 0.0
    open_cost = 0.0

    for symbol, position in state["positions"].items():
        price = prices.get(symbol)

        if price is None:
            price = safe_float(position["entry_price"])

        open_market_value += (
            safe_float(position["quantity"]) * price
        )

        open_cost += safe_float(position.get("cost"))

    equity = cash + open_market_value

    closed_net = sum(
        safe_float(trade.get("net_pnl"))
        for trade in state["closed_trades"]
    )

    unrealized = open_market_value - open_cost

    initial = safe_float(state["initial_balance"])

    ledger_expected = initial + closed_net + unrealized

    reconciliation_gap = equity - ledger_expected

    return {
        "cash": cash,
        "open_market_value": open_market_value,
        "open_cost": open_cost,
        "equity": equity,
        "closed_net": closed_net,
        "unrealized": unrealized,
        "ledger_expected": ledger_expected,
        "gap": reconciliation_gap,
    }


def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Telegram ayarları bulunamadı.")
        return

    url = (
        f"https://api.telegram.org/bot{token}/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": "true",
    }).encode()

    request = urllib.request.Request(
        url,
        data=payload,
        headers=HEADERS
    )

    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            response.read()
    except Exception as error:
        print("Telegram gönderim hatası:", error)


def build_report(state, analyses, errors, rejected):
    prices = {}

    for symbol in state["positions"]:
        try:
            prices[symbol] = market_price(symbol)
        except Exception:
            prices[symbol] = state["positions"][symbol]["entry_price"]

    reconciliation = portfolio_reconciliation(state, prices)
    performance = performance_summary(state)

    equity = reconciliation["equity"]

    daily_start = safe_float(
        state["daily"].get("start_equity", STARTING_BALANCE)
    )

    daily_change = (
        (equity / daily_start - 1) * 100
        if daily_start
        else 0
    )

    total_change = (
        equity - state["initial_balance"]
    )

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {now_utc().strftime('%Y-%m-%d %H:%M UTC')}",
        f"API: {BASE_URL}",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "Haftalık veri yetersizse haftalık ağırlık çıkarılır.",
        "Günlük ve 4 saatlik ağırlıklar yeniden ölçeklenir.",
        "--------------------------------",
        f"Taranan: {len(analyses) + len(errors)}",
        f"Analiz edilen: {len(analyses)}",
        f"Analiz hatası: {len(errors)}",
        f"Birleşik AL adayı: {sum(1 for a in analyses if a['approved'])}",
        f"Açık sanal pozisyon: {len(state['positions'])}",
        "--------------------------------",
        "SANAL PORTFÖY",
        f"Başlangıç: {state['initial_balance']:.2f} TL",
        f"Nakit: {reconciliation['cash']:.2f} TL",
        f"Açık pozisyon piyasa değeri: {reconciliation['open_market_value']:.2f} TL",
        f"Toplam değer: {equity:.2f} TL",
        f"Toplam sonuç: {total_change:+.2f} TL",
        f"Günlük değişim: %{daily_change:+.2f}",
        f"Günlük zarar kilidi: {'AKTİF' if state['daily'].get('loss_locked') else 'PASİF'}",
        "--------------------------------",
        "PORTFÖY MUTABAKATI",
        f"Kapanan işlemler net sonucu: {reconciliation['closed_net']:+.2f} TL",
        f"Açık pozisyon gerçekleşmemiş sonucu: {reconciliation['unrealized']:+.2f} TL",
        f"Beklenen portföy değeri: {reconciliation['ledger_expected']:.2f} TL",
        f"Gerçek portföy değeri: {reconciliation['equity']:.2f} TL",
        f"Açıklanamayan fark: {reconciliation['gap']:+.4f} TL",
        "--------------------------------",
        "İŞLEM PERFORMANSI",
        f"Kapanan kayıt: {performance['count']}",
        f"Kâr / Zarar / Başabaş: {performance['wins']} / {performance['losses']} / {performance['breakeven']}",
        f"Başarı oranı: %{performance['win_rate']:.1f}",
        f"Kâr faktörü: {performance['profit_factor']:.3f}",
        f"İşlem başına sonuç: {performance['average']:+.4f} TL",
        f"İşlem kayıtlarının net toplamı: {performance['total']:+.2f} TL",
        "--------------------------------",
        "AÇIK POZİSYONLAR",
    ]

    if state["positions"]:
        for symbol, position in state["positions"].items():
            price = prices.get(symbol, position["entry_price"])

            change = (
                price / position["entry_price"] - 1
            ) * 100

            lines.append(
                f"{symbol}: giriş {position['entry_price']:.8f} | "
                f"son {price:.8f} | değişim %{change:+.2f}"
            )
    else:
        lines.append("Açık pozisyon yok.")

    lines.extend([
        "--------------------------------",
        "GÖLGE SİNYAL TAKİBİ",
    ])

    for horizon in SHADOW_HORIZONS:
        summary = shadow_summary(state, horizon)

        lines.append(
            f"{horizon}: {summary['count']} ölçüm | "
            f"Bekleyen: {summary['pending']} | "
            f"Başarı %{summary['success']:.1f} | "
            f"Ortalama {summary['average']:+.2f}%"
        )

    lines.extend([
        "--------------------------------",
        "24 SAAT PUAN GRUPLARI",
    ])

    bands = shadow_score_bands(state, "24h")

    lines.extend(bands if bands else ["Henüz yeterli ölçüm yok."])

    lines.extend([
        "--------------------------------",
        "EN ÇOK RED NEDENLERİ",
    ])

    for reason, count in sorted(
        rejected.items(),
        key=lambda item: item[1],
        reverse=True
    )[:10]:
        lines.append(f"{reason}: {count}")

    if errors:
        lines.extend([
            "--------------------------------",
            "ANALİZ HATALARI",
        ])

        for symbol, error in errors[:10]:
            lines.append(f"{symbol}: {error}")

    lines.extend([
        "--------------------------------",
        "GERÇEK EMİR: KAPALI",
        "Komisyon ve kayma sanal hesaplamaya dahildir.",
    ])

    return "\n".join(lines)


def run_scan():
    state = load_state()

    reset_daily_if_needed(state)

    update_positions(state)
    update_shadow(state)

    symbols = get_symbols()

    analyses = []
    errors = []
    rejected = {}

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
                analysis = future.result()
                analyses.append(analysis)

                if analysis["approved"]:
                    add_shadow_signal(state, analysis)

                else:
                    for reason in analysis["reasons"]:
                        rejected[reason] = (
                            rejected.get(reason, 0) + 1
                        )

            except Exception as error:
                errors.append(
                    (symbol, f"{type(error).__name__}: {error}")
                )

    approved = sorted(
        [item for item in analyses if item["approved"]],
        key=lambda item: item["combined"],
        reverse=True
    )

    check_daily_lock(state)

    if not state["daily"].get("loss_locked"):
        for analysis in approved:
            if len(state["positions"]) >= MAX_OPEN_POSITIONS:
                break

            if analysis["symbol"] in state["positions"]:
                continue

            open_position(state, analysis)

    update_positions(state)
    update_shadow(state)
    check_daily_lock(state)

    report = build_report(
        state,
        analyses,
        errors,
        rejected
    )

    print(report)

    telegram_send(report)

    save_state(state)


if __name__ == "__main__":
    try:
        run_scan()
    except Exception as error:
        message = (
            f"MASA TARAYICI {VERSION} KRİTİK HATA\n"
            f"{type(error).__name__}: {error}"
        )

        print(message)
        telegram_send(message)
        raise
