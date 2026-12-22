import concurrent.futures
import json
import math
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# =========================================================
# MASA TARAYICI 7.6
# BINANCE SPOT | SANAL ISLEM | GOLGE ANALIZ
# MUHASEBE VE GOLGE RAPORLAMA DUZELTMELERI
# GERCEK EMIRLER KAPALI
# =========================================================

VERSION = "7.6"
BASE_URL = "https://api.binance.com"
STATE_FILE = "paper_state.json"

REAL_ORDERS_ENABLED = False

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
MIN_COMBINED_SCORE = 72

MIN_WEEKLY_SCORE = 25
MIN_VOLUME_RATIO = 0.90

RSI_MIN = 44
RSI_MAX = 68

MAX_DAILY_ATR_PERCENT = 7.5
MAX_4H_ATR_PERCENT = 4.5

STOP_ATR_MULTIPLIER = 1.5
TARGET_ATR_MULTIPLIER = 2.5
MIN_NET_REWARD_RISK = 1.20

SHADOW_HORIZONS = (4, 12, 24)
SHADOW_MAX_RECORDS = 1500
SHADOW_COOLDOWN_HOURS = 4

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


def utc_now():
    return datetime.now(timezone.utc)


def iso_now():
    return utc_now().isoformat()


def parse_time(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result
    except Exception:
        return None


def safe_float(value, default=0.0):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except Exception:
        return default


def api_get(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE_URL + path + (("?" + query) if query else "")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "MasaTarayici/7.6"}
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def telegram_send(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "disable_web_page_preview": "true"
    }).encode()

    try:
        request = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status == 200
    except Exception:
        return False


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
        "performance": {}
    }


def load_state():
    if not os.path.exists(STATE_FILE):
        return default_state()

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            return default_state()

        defaults = default_state()
        for key, value in defaults.items():
            if key not in state or state[key] is None:
                state[key] = value

        for key in (
            "positions", "trades", "history", "shadow_active",
            "shadow_history", "shadow_snapshots"
        ):
            if not isinstance(state.get(key), list):
                state[key] = []

        for key in ("cooldowns", "last_alerts", "performance"):
            if not isinstance(state.get(key), dict):
                state[key] = {}

        state["initial_balance"] = safe_float(
            state.get("initial_balance"),
            STARTING_CASH
        )
        state["initial_cash"] = safe_float(
            state.get("initial_cash"),
            state["initial_balance"]
        )
        state["cash"] = safe_float(
            state.get("cash"),
            state["initial_cash"]
        )

        return state

    except Exception:
        return default_state()


def save_state(state):
    state["version"] = VERSION
    state["updated_at"] = iso_now()

    temporary = STATE_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=2)

    os.replace(temporary, STATE_FILE)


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
        if any(symbol.endswith(suffix) for suffix in LEVERAGED_SUFFIXES):
            continue

        symbols.append(symbol)

    return symbols[:MAX_SYMBOLS]


def get_klines(symbol, interval, limit=120):
    return api_get("/api/v3/klines", {
        "symbol": symbol,
        "interval": interval,
        "limit": limit
    })


def calculate_rsi(closes, period=14):
    if len(closes) <= period:
        return 50.0

    gains = []
    losses = []

    for index in range(1, period + 1):
        change = closes[index] - closes[index - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    average_gain = sum(gains) / period
    average_loss = sum(losses) / period

    for index in range(period + 1, len(closes)):
        change = closes[index] - closes[index - 1]
        average_gain = (
            average_gain * (period - 1) + max(change, 0)
        ) / period
        average_loss = (
            average_loss * (period - 1) + max(-change, 0)
        ) / period

    if average_loss == 0:
        return 100.0

    rs = average_gain / average_loss
    return 100 - (100 / (1 + rs))


def calculate_atr(klines, period=14):
    if len(klines) < period + 1:
        return 0.0

    ranges = []

    for index in range(1, len(klines)):
        high = safe_float(klines[index][2])
        low = safe_float(klines[index][3])
        previous_close = safe_float(klines[index - 1][4])

        ranges.append(max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close)
        ))

    return sum(ranges[-period:]) / period


def calculate_timeframe_score(klines):
    if len(klines) < 60:
        raise ValueError("Yetersiz mum verisi")

    closes = [safe_float(row[4]) for row in klines]
    volumes = [safe_float(row[5]) for row in klines]

    current = closes[-1]
    ema20 = sum(closes[-20:]) / 20
    ema50 = sum(closes[-50:]) / 50

    momentum = (
        (current / closes[-10] - 1) * 100
        if closes[-10] else 0
    )

    rsi = calculate_rsi(closes)
    average_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        volumes[-1] / average_volume
        if average_volume > 0 else 0
    )

    score = 50.0

    if current > ema20:
        score += 10
    else:
        score -= 8

    if ema20 > ema50:
        score += 12
    else:
        score -= 8

    score += max(-12, min(12, momentum * 2))

    if 48 <= rsi <= 65:
        score += 10
    elif rsi > 72 or rsi < 35:
        score -= 10

    if volume_ratio >= 1.2:
        score += 8
    elif volume_ratio < 0.7:
        score -= 8

    return {
        "score": max(0, min(100, score)),
        "rsi": rsi,
        "volume_ratio": volume_ratio,
        "atr": calculate_atr(klines),
        "price": current
    }


def analyze_symbol(symbol):
    daily = get_klines(symbol, "1d", 100)
    four_hour = get_klines(symbol, "4h", 100)
    weekly = get_klines(symbol, "1w", 80)

    d = calculate_timeframe_score(daily)
    h = calculate_timeframe_score(four_hour)
    w = calculate_timeframe_score(weekly)

    price = h["price"]
    daily_atr_percent = (
        d["atr"] / price * 100 if price else 0
    )
    four_hour_atr_percent = (
        h["atr"] / price * 100 if price else 0
    )

    combined = (
        d["score"] * DAILY_WEIGHT
        + h["score"] * FOUR_HOUR_WEIGHT
        + w["score"] * WEEKLY_WEIGHT
    )

    reasons = []

    if d["score"] < MIN_DAILY_SCORE:
        reasons.append("Günlük puan yetersiz")
    if h["score"] < MIN_4H_SCORE:
        reasons.append("4 saatlik puan yetersiz")
    if w["score"] < MIN_WEEKLY_SCORE:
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

    net_reward = target_distance - (
        price * (FEE_RATE * 2 + SLIPPAGE * 2)
    )
    net_risk = stop_distance + (
        price * (FEE_RATE * 2 + SLIPPAGE * 2)
    )

    reward_risk = net_reward / net_risk if net_risk > 0 else 0

    if reward_risk < MIN_NET_REWARD_RISK:
        reasons.append("Net ödül/risk yetersiz")

    return {
        "symbol": symbol,
        "price": price,
        "score": round(combined, 2),
        "daily_score": round(d["score"], 2),
        "four_hour_score": round(h["score"], 2),
        "weekly_score": round(w["score"], 2),
        "rsi": round(h["rsi"], 2),
        "volume_ratio": round(h["volume_ratio"], 3),
        "daily_atr_percent": round(daily_atr_percent, 3),
        "four_hour_atr_percent": round(four_hour_atr_percent, 3),
        "atr": h["atr"],
        "reward_risk": round(reward_risk, 3),
        "approved": len(reasons) == 0,
        "reasons": reasons
    }


def get_ticker_price(symbol):
    result = api_get("/api/v3/ticker/price", {"symbol": symbol})
    return safe_float(result.get("price"))


def get_quote_to_tl_rate(quote):
    if quote == "TRY":
        return 1.0
    if quote == "USDT":
        try:
            return get_ticker_price("USDTTRY")
        except Exception:
            return 0.0
    return 0.0


def symbol_quote(symbol):
    if symbol.endswith("USDT"):
        return "USDT"
    if symbol.endswith("TRY"):
        return "TRY"
    return ""


def portfolio_value(state):
    total = safe_float(state.get("cash"))
    for position in state.get("positions", []):
        symbol = position.get("symbol")
        try:
            price = get_ticker_price(symbol)
        except Exception:
            price = safe_float(position.get("last_price"))
        position["last_price"] = price

        quote = symbol_quote(symbol)
        rate = get_quote_to_tl_rate(quote)

        quantity = safe_float(position.get("quantity"))
        total += quantity * price * rate

    return total


def position_cost_tl(position):
    return safe_float(position.get("cost_tl"))


def open_paper_position(state, analysis):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Gerçek emirler bu sürümde kapalıdır.")

    if len(state["positions"]) >= MAX_POSITIONS:
        return False

    symbol = analysis["symbol"]
    if any(p.get("symbol") == symbol for p in state["positions"]):
        return False

    quote = symbol_quote(symbol)
    rate = get_quote_to_tl_rate(quote)
    if rate <= 0:
        return False

    cash = safe_float(state.get("cash"))
    allocation = min(
        cash,
        state["initial_cash"] * MAX_POSITION_CASH_PERCENT
    )

    if allocation <= 1:
        return False

    entry_price = analysis["price"] * (1 + SLIPPAGE)
    quantity_quote = allocation / rate
    quantity = quantity_quote / entry_price

    entry_fee_quote = quantity_quote * FEE_RATE
    total_cost_tl = (quantity_quote + entry_fee_quote) * rate

    if total_cost_tl > cash:
        return False

    state["cash"] = cash - total_cost_tl

    atr = safe_float(analysis["atr"])
    stop = entry_price - atr * STOP_ATR_MULTIPLIER
    target = entry_price + atr * TARGET_ATR_MULTIPLIER

    state["positions"].append({
        "symbol": symbol,
        "entry": entry_price,
        "entry_price": entry_price,
        "quantity": quantity,
        "cost": total_cost_tl,
        "cost_tl": total_cost_tl,
        "entry_fee": entry_fee_quote * rate,
        "stop": stop,
        "target": target,
        "peak_price": entry_price,
        "last_price": entry_price,
        "opened": iso_now(),
        "entry_score": analysis["score"],
        "risk_label": "NORMAL",
        "quote_asset": quote
    })

    return True


def close_paper_position(state, position, exit_price, reason):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Gerçek emirler bu sürümde kapalıdır.")

    symbol = position["symbol"]
    quote = position.get("quote_asset") or symbol_quote(symbol)
    rate = get_quote_to_tl_rate(quote)

    if rate <= 0:
        return False

    quantity = safe_float(position.get("quantity"))
    entry_price = safe_float(
        position.get("entry_price", position.get("entry"))
    )

    executed_exit = exit_price * (1 - SLIPPAGE)
    gross_proceeds_quote = quantity * executed_exit
    exit_fee_quote = gross_proceeds_quote * FEE_RATE
    net_proceeds_tl = (
        gross_proceeds_quote - exit_fee_quote
    ) * rate

    entry_cost_tl = safe_float(
        position.get("cost_tl", position.get("cost"))
    )

    pnl_tl = net_proceeds_tl - entry_cost_tl

    state["cash"] = safe_float(state.get("cash")) + net_proceeds_tl

    trade = {
        "symbol": symbol,
        "entry_price": entry_price,
        "exit_price": executed_exit,
        "quantity": quantity,
        "entry_cost_tl": entry_cost_tl,
        "exit_value_tl": net_proceeds_tl,
        "entry_fee_tl": safe_float(position.get("entry_fee")),
        "exit_fee_tl": exit_fee_quote * rate,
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
        symbol = position.get("symbol")

        try:
            price = get_ticker_price(symbol)
        except Exception:
            continue

        if price <= 0:
            continue

        position["last_price"] = price
        position["peak_price"] = max(
            safe_float(position.get("peak_price")),
            price
        )

        stop = safe_float(position.get("stop"))
        target = safe_float(position.get("target"))

        if price <= stop:
            close_paper_position(state, position, price, "STOP")
        elif price >= target:
            close_paper_position(state, position, price, "HEDEF")


def create_shadow_record(state, analysis):
    now = utc_now()
    symbol = analysis["symbol"]

    for record in state["shadow_active"]:
        if record.get("symbol") == symbol:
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
        "daily_atr_percent": analysis["daily_atr_percent"],
        "four_hour_atr_percent": analysis["four_hour_atr_percent"],
        "volume_ratio": analysis["volume_ratio"],
        "risk_label": "NORMAL",
        "snapshots": {},
        "completed": None,
        "schema_version": 2,
        "cohort_version": VERSION
    })


def update_shadow_history(state):
    now = utc_now()
    remaining = []

    for record in state["shadow_active"]:
        created = parse_time(record.get("created"))
        if not created:
            continue

        entry = safe_float(record.get("entry_price"))
        symbol = record.get("symbol")

        if entry <= 0 or not symbol:
            continue

        try:
            current_price = get_ticker_price(symbol)
        except Exception:
            remaining.append(record)
            continue

        elapsed = (now - created).total_seconds() / 3600
        snapshots = record.setdefault("snapshots", {})

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)
            if key in snapshots or elapsed < horizon:
                continue

            change = (current_price / entry - 1) * 100

            snapshots[key] = {
                "price": current_price,
                "change_percent": change,
                "recorded": now.isoformat(),
                "actual_elapsed_hours": elapsed,
                "delay_minutes": max(0, (elapsed - horizon) * 60)
            }

        if all(str(h) in snapshots for h in SHADOW_HORIZONS):
            record["completed"] = now.isoformat()
            record["final_price"] = current_price
            record["final_change_percent"] = (
                current_price / entry - 1
            ) * 100
            record["completion_reason"] = "24_SAAT_OLCUM_TAMAMLANDI"
            state["shadow_history"].append(record)
        else:
            remaining.append(record)

    state["shadow_active"] = remaining
    state["shadow_history"] = state["shadow_history"][-SHADOW_MAX_RECORDS:]


def get_shadow_statistics(records, horizon):
    key = str(horizon)
    measured = []
    pending = 0
    elapsed_values = []

    for record in records:
        snapshots = record.get("snapshots", {})
        snapshot = snapshots.get(key) if isinstance(snapshots, dict) else None

        if isinstance(snapshot, dict):
            value = snapshot.get("change_percent")
            if value is not None:
                measured.append(safe_float(value))
                elapsed = safe_float(snapshot.get("actual_elapsed_hours"))
                if elapsed > 0:
                    elapsed_values.append(elapsed)
        else:
            created = parse_time(record.get("created"))
            if created:
                age = (utc_now() - created).total_seconds() / 3600
                if age < horizon:
                    pending += 1

    wins = sum(1 for value in measured if value > 0)
    losses = sum(1 for value in measured if value < 0)
    average = sum(measured) / len(measured) if measured else 0
    win_rate = wins / len(measured) * 100 if measured else 0
    average_elapsed = (
        sum(elapsed_values) / len(elapsed_values)
        if elapsed_values else 0
    )

    return {
        "measured": len(measured),
        "pending": pending,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "average": average,
        "average_elapsed": average_elapsed
    }


def calculate_performance(state):
    trades = state.get("trades", [])
    wins = []
    losses = []
    breakeven = 0
    classified = 0
    unclassified = 0

    for trade in trades:
        pnl = trade.get("pnl_tl")
        if pnl is None:
            pnl = trade.get("pnl")
        if pnl is None:
            unclassified += 1
            continue

        pnl = safe_float(pnl)
        classified += 1

        if pnl > 0.000001:
            wins.append(pnl)
        elif pnl < -0.000001:
            losses.append(abs(pnl))
        else:
            breakeven += 1

    total_profit = sum(wins)
    total_loss = sum(losses)
    total_result = total_profit - total_loss

    profit_factor = (
        total_profit / total_loss if total_loss > 0
        else (999.0 if total_profit > 0 else 0.0)
    )

    expectancy = (
        total_result / classified if classified else 0.0
    )

    result = {
        "closed": len(trades),
        "classified": classified,
        "unclassified": unclassified,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": breakeven,
        "win_rate": (
            len(wins) / classified * 100 if classified else 0
        ),
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "total_profit": total_profit,
        "total_loss": total_loss,
        "total_result": total_result
    }

    state["performance"] = result
    return result


def calculate_equity(state):
    cash = safe_float(state.get("cash"))
    positions_value = 0.0

    for position in state.get("positions", []):
        symbol = position.get("symbol")
        quantity = safe_float(position.get("quantity"))
        quote = position.get("quote_asset") or symbol_quote(symbol)

        try:
            price = get_ticker_price(symbol)
        except Exception:
            price = safe_float(position.get("last_price"))

        try:
            rate = get_quote_to_tl_rate(quote)
        except Exception:
            rate = 0.0

        position["last_price"] = price
        positions_value += quantity * price * rate

    return cash + positions_value


def build_report(state, scanned, analyzed, approved, rejection_counts):
    performance = calculate_performance(state)
    equity = calculate_equity(state)

    initial = safe_float(
        state.get("initial_cash"),
        STARTING_CASH
    )
    cash = safe_float(state.get("cash"))
    portfolio_result = equity - initial

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {utc_now().strftime('%Y-%m-%d %H:%M UTC')}",
        "Puanlar kazanma olasılığı değildir.",
        "Gerçek emir gönderimi kapalıdır.",
        "--------------------------------",
        f"Taranan: {scanned}",
        f"Analiz edilen: {analyzed}",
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
        (
            f"Portföy - işlem farkı: "
            f"{portfolio_result - performance['total_result']:+.2f} TL"
        ),
        "--------------------------------",
        "GÖLGE SİNYAL TAKİBİ"
    ]

    records = state.get("shadow_history", []) + state.get("shadow_active", [])

    for horizon in SHADOW_HORIZONS:
        stats = get_shadow_statistics(records, horizon)
        lines.append(
            f"{horizon} saat: {stats['measured']} ölçüm | "
            f"Bekleyen: {stats['pending']} | "
            f"Başarı %{stats['win_rate']:.1f} | "
            f"Ortalama {stats['average']:+.2f}% | "
            f"Ort. süre {stats['average_elapsed']:.1f} saat"
        )

    lines.extend([
        "--------------------------------",
        "EN ÇOK RED NEDENLERİ"
    ])

    for reason, count in sorted(
        rejection_counts.items(),
        key=lambda item: item[1],
        reverse=True
    )[:8]:
        lines.append(f"{reason}: {count}")

    if approved == 0:
        lines.extend([
            "--------------------------------",
            "Bu taramada birleşik AL sinyali yok."
        ])

    return "\n".join(lines)


def run_scan():
    state = load_state()

    manage_positions(state)
    update_shadow_history(state)

    try:
        symbols = get_exchange_symbols()
    except Exception as error:
        telegram_send(f"MASA TARAYICI {VERSION}\nBinance sembol listesi alınamadı: {error}")
        save_state(state)
        return

    scanned = len(symbols)
    analyzed = 0
    approved = []
    rejection_counts = {}

    def analyze_one(symbol):
        try:
            return analyze_symbol(symbol)
        except Exception:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(analyze_one, symbols))

    for result in results:
        if result is None:
            continue

        analyzed += 1

        if result["approved"]:
            approved.append(result)
            create_shadow_record(state, result)
        else:
            for reason in result["reasons"]:
                rejection_counts[reason] = (
                    rejection_counts.get(reason, 0) + 1
                )

    approved.sort(key=lambda item: item["score"], reverse=True)

    for analysis in approved:
        if len(state["positions"]) >= MAX_POSITIONS:
            break

        symbol = analysis["symbol"]
        if any(p.get("symbol") == symbol for p in state["positions"]):
            continue

        last_alert = parse_time(state["last_alerts"].get(symbol))
        if last_alert and utc_now() - last_alert < timedelta(
            hours=ALERT_COOLDOWN_HOURS
        ):
            continue

        if open_paper_position(state, analysis):
            state["last_alerts"][symbol] = iso_now()

    state["scan_count"] = int(state.get("scan_count", 0)) + 1

    report = build_report(
        state,
        scanned,
        analyzed,
        len(approved),
        rejection_counts
    )

    telegram_send(report)
    save_state(state)


def main():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Bu sürüm gerçek emir gönderemez.")

    try:
        run_scan()
    except Exception as error:
        telegram_send(
            f"MASA TARAYICI {VERSION}\n"
            f"Tarama hatası: {type(error).__name__}: {error}"
        )
        raise


if __name__ == "__main__":
    main()
