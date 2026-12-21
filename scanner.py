import concurrent.futures
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# =========================================================
# MASA TARAYICI 7.2
# KARLILIK VE FILTRE BASARI ANALIZI
# KOMISYON VE KAYMA DAHIL
# GERCEK EMIR GONDERMEZ
# =========================================================

VERSION = "7.2"
BASE_URL = "https://data-api.binance.vision"
STATE_FILE = "paper_state.json"
REAL_ORDERS_ENABLED = False

# PORTFOY / RISK
STARTING_BALANCE = 100.0
RISK_PER_TRADE = 0.01
MAX_DAILY_LOSS = 0.03
MAX_TRADE_VALUE = 20.0
MAX_POSITIONS = 5
FEE_RATE = 0.001
SLIPPAGE_RATE = 0.0005
MIN_TRADE_VALUE = 1.0

# ATR / STOP / HEDEF
ATR_STOP_MULTIPLIER = 1.5
ATR_TARGET_MULTIPLIER = 2.4
MAX_ATR_PERCENT = 0.075
MAX_4H_ATR_PERCENT = 0.045
MAX_STOP_PERCENT = 0.045
MAX_TARGET_PERCENT = 0.10
MIN_NET_REWARD_RISK = 1.20

# KAR KORUMA
PROFIT_LOCK_1_ACTIVATION = 0.012
PROFIT_LOCK_1_LEVEL = 0.003
PROFIT_LOCK_2_ACTIVATION = 0.020
PROFIT_LOCK_2_LEVEL = 0.008
TRAILING_ACTIVATION = 0.030
TRAILING_DISTANCE_MIN = 0.010
TRAILING_DISTANCE_MAX = 0.018
TRAILING_TIGHTEN_ACTIVATION = 0.050
TRAILING_TIGHT_DISTANCE = 0.012
SELL_SIGNAL_MAX_GAIN = 0.010

REENTRY_WAIT_HOURS = 12

# TARAMA
USDT_PAIR_COUNT = 40
TRY_PAIR_COUNT = 20
MAX_WORKERS = 8
REPORT_EVERY_SCAN = True

# GIRIS FILTRELERI
DAILY_BUY_SCORE_MIN = 50
FOUR_HOUR_BUY_SCORE_MIN = 58
WEEKLY_RISK_SCORE_MIN = 35
MIN_VOLUME_RATIO = 0.90
MIN_ENTRY_RSI = 44
MAX_ENTRY_RSI = 68
COMBINED_BUY_SCORE_MIN = 72

# PUAN AGIRLIKLARI
DAILY_WEIGHT = 0.30
FOUR_HOUR_WEIGHT = 0.50
WEEKLY_WEIGHT = 0.20

WEEKLY_SELL_PENALTY = 12.0
WEEKLY_WEAK_PENALTY = 6.0
VOLATILITY_SCORE_PENALTY = 6.0
SELL_SCORE_MIN = 80

# IZLEME
WATCHLIST_SCORE_MIN = 50
WATCHLIST_LIMIT = 5

# GOLGE SINYAL
SHADOW_SCORE_MIN = 50
SHADOW_MAX_ACTIVE = 50
SHADOW_HISTORY_LIMIT = 1000
SHADOW_HORIZONS = [4, 12, 24]
SHADOW_MAX_AGE_HOURS = 48
SHADOW_SNAPSHOT_GRACE_MINUTES = 45

# 7.2: Filtre analizi icin birden fazla engeli olan
# adaylar da golge takibine alinabilir.
SHADOW_MAX_REJECTIONS = 99

# PUAN GRUPLARI
SCORE_BANDS = [
    (50, 59.99, "50-59"),
    (60, 69.99, "60-69"),
    (70, 79.99, "70-79"),
    (80, 89.99, "80-89"),
    (90, 100, "90-100")
]

# ATR RISK CARPANLARI
RISK_LEVELS = [
    (0.018, 1.00, "NORMAL"),
    (0.028, 0.75, "ORTA"),
    (0.038, 0.50, "YUKSEK"),
    (0.045, 0.25, "COK YUKSEK")
]

STABLECOINS = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD",
    "USDP", "DAI", "USDE", "USDS", "PYUSD",
    "EURC", "USTC", "BFUSD", "USDD", "FRAX",
    "LUSD", "GUSD", "RLUSD", "USD1", "XUSD"
}

LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

REJECTION_KEYS = [
    "HAFTALIK_RISK",
    "FIYAT_ASIRI_UZAK",
    "GUNLUK_PUAN",
    "4_SAATLIK_TREND",
    "4_SAAT_RSI",
    "4_SAAT_HACIM",
    "4_SAAT_TREND_ONAYI",
    "FIYAT_ATR",
    "ASIRI_OYNAKLIK",
    "STABLECOIN_VEYA_KALDIRACLI",
    "NET_ODUL_RISK",
    "BIRLESIK_PUAN"
]

# =========================================================
# ZAMAN
# =========================================================

def now():
    return datetime.now(timezone.utc)


def iso_now():
    return now().isoformat()


def parse_datetime(value):
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)
        return result
    except Exception:
        return None


# =========================================================
# TELEGRAM
# =========================================================

def telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("TELEGRAM AYARLARI EKSIK.")
        print(message)
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    chunks = [
        message[i:i + 3900]
        for i in range(0, len(message), 3900)
    ]

    success = True

    for chunk in chunks:
        payload = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": chunk
        }).encode()

        request = urllib.request.Request(
            url,
            data=payload,
            method="POST"
        )

        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                result = json.loads(response.read().decode())

                if not result.get("ok"):
                    success = False
                    print("Telegram API hatasi:", result)

        except Exception as exc:
            success = False
            print("Telegram gonderim hatasi:", exc)

    return success


# =========================================================
# BINANCE API
# =========================================================

def http_get(path, params=None):
    url = BASE_URL + path

    if params:
        url += "?" + urllib.parse.urlencode(params)

    last_error = None

    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": f"MasaTarayici/{VERSION}"}
            )

            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read().decode())

        except Exception as exc:
            last_error = exc
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(f"Binance API hatasi: {last_error}")


def get_usdt_try_rate():
    data = http_get(
        "/api/v3/ticker/price",
        {"symbol": "USDTTRY"}
    )

    rate = float(data["price"])

    if rate <= 0:
        raise RuntimeError("USDTTRY kuru gecersiz.")

    return rate


# =========================================================
# PARITE LISTESI
# =========================================================

def base_asset(symbol):
    if symbol.endswith("USDT"):
        return symbol[:-4]

    if symbol.endswith("TRY"):
        return symbol[:-3]

    return symbol


def is_blocked_base(base):
    return (
        base in STABLECOINS
        or base.endswith(LEVERAGED_SUFFIXES)
    )


def get_symbols(usdt_try, existing_symbols=None):
    existing_symbols = existing_symbols or set()

    info = http_get("/api/v3/exchangeInfo")
    tickers = http_get("/api/v3/ticker/24hr")

    allowed = {}
    prices = {}

    for item in info.get("symbols", []):
        if (
            item.get("status") != "TRADING"
            or item.get("quoteAsset") not in ("USDT", "TRY")
            or item.get("isSpotTradingAllowed") is False
        ):
            continue

        allowed[item["symbol"]] = item

    usdt_pairs = []
    try_pairs = []

    for ticker in tickers:
        symbol = ticker.get("symbol")

        if symbol not in allowed:
            continue

        item = allowed[symbol]
        base = item["baseAsset"]
        quote = item["quoteAsset"]

        try:
            price = float(ticker["lastPrice"])
            volume = float(ticker["quoteVolume"])
        except (TypeError, ValueError, KeyError):
            continue

        if price <= 0 or volume <= 0:
            continue

        prices[symbol] = price

        if is_blocked_base(base):
            continue

        volume_usdt = (
            volume if quote == "USDT"
            else volume / usdt_try
        )

        row = (symbol, base, volume_usdt)

        if quote == "USDT":
            usdt_pairs.append(row)
        else:
            try_pairs.append(row)

    usdt_pairs.sort(key=lambda x: x[2], reverse=True)
    try_pairs.sort(key=lambda x: x[2], reverse=True)

    selected = []
    selected_bases = set()

    for symbol, base, volume in usdt_pairs:
        if len(selected) >= USDT_PAIR_COUNT:
            break

        if base not in selected_bases:
            selected.append(symbol)
            selected_bases.add(base)

    try_count = 0

    for symbol, base, volume in try_pairs:
        if try_count >= TRY_PAIR_COUNT:
            break

        if base not in selected_bases:
            selected.append(symbol)
            selected_bases.add(base)
            try_count += 1

    for symbol in existing_symbols:
        if symbol in allowed and symbol not in selected:
            selected.append(symbol)

    return selected, prices


def convert_prices_to_try(prices, usdt_try):
    return {
        symbol: (
            price * usdt_try
            if symbol.endswith("USDT")
            else price
        )
        for symbol, price in prices.items()
    }


# =========================================================
# MUM VERILERI
# =========================================================

def get_klines(symbol, interval, limit=120):
    rows = http_get(
        "/api/v3/klines",
        {
            "symbol": symbol,
            "interval": interval,
            "limit": limit
        }
    )

    current_ms = int(time.time() * 1000)
    result = []

    for row in rows:
        candle = {
            "open_time": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
            "close_time": int(row[6])
        }

        if candle["close_time"] < current_ms:
            result.append(candle)

    return result


# =========================================================
# TEKNIK GOSTERGELER
# =========================================================

def ema(values, period):
    if len(values) < period:
        return []

    alpha = 2.0 / (period + 1)
    result = [float(values[0])]

    for value in values[1:]:
        result.append(
            alpha * float(value)
            + (1 - alpha) * result[-1]
        )

    return result


def rsi(values, period=14):
    if len(values) <= period:
        return 50.0

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0.0) for x in changes]
    losses = [max(-x, 0.0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (
            (period - 1) * avg_gain + gains[i]
        ) / period

        avg_loss = (
            (period - 1) * avg_loss + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss

    return 100.0 - (100.0 / (1.0 + rs))


def atr(candles, period=14):
    if len(candles) <= period:
        return 0.0

    ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous_close = candles[i - 1]["close"]

        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous_close),
            abs(current["low"] - previous_close)
        ))

    return sum(ranges[-period:]) / period


# =========================================================
# PUANLAMA
# =========================================================

def analyze(candles):
    if len(candles) < 60:
        return None

    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e12 = ema(closes, 12)
    e26 = ema(closes, 26)

    if not all((e20, e50, e12, e26)):
        return None

    macd = [
        a - b for a, b in zip(e12, e26)
    ]

    signal = ema(macd, 9)

    if not signal:
        return None

    current_rsi = rsi(closes)

    recent_volume = sum(volumes[-5:]) / 5
    base_volume = sum(volumes[-20:-5]) / 15

    volume_ratio = (
        recent_volume / base_volume
        if base_volume > 0 else 0.0
    )

    buy = 0

    buy += 15 if closes[-1] > e20[-1] else 0
    buy += 15 if e20[-1] > e50[-1] else 0
    buy += 10 if closes[-1] > e50[-1] else 0

    buy += (
        10 if 42 <= current_rsi <= 70
        else 5 if (
            38 <= current_rsi < 42
            or 70 < current_rsi <= 75
        )
        else 0
    )

    buy += 15 if macd[-1] > signal[-1] else 0
    buy += 10 if closes[-1] > closes[-6] else 0
    buy += 10 if e20[-1] > e20[-4] else 0

    buy += (
        5 if volume_ratio >= 1.0
        else 3 if volume_ratio >= 0.85
        else 0
    )

    buy += 10 if closes[-1] > closes[-2] else 0

    sell = 0
    sell += 25 if closes[-1] < e20[-1] else 0
    sell += 25 if e20[-1] < e50[-1] else 0
    sell += 25 if macd[-1] < signal[-1] else 0
    sell += 25 if closes[-1] < closes[-6] else 0

    return {
        "buy_score": min(buy, 100),
        "sell_score": min(sell, 100),
        "rsi": current_rsi,
        "volume_ratio": volume_ratio,
        "atr": atr(candles),
        "close": closes[-1],
        "ema20": e20[-1],
        "ema50": e50[-1],
        "trend_up": e20[-1] > e50[-1],
        "above_ema50": closes[-1] > e50[-1]
    }


# =========================================================
# HAFTALIK RISK
# =========================================================

def weekly_risk_check(weekly):
    if weekly is None:
        return False, "VERI_YETERSIZ"

    if weekly["sell_score"] >= 90:
        return False, "HAFTALIK_SAT"

    if weekly["close"] < weekly["ema50"] * 0.97:
        return False, "EMA50_ZAYIF"

    if weekly["buy_score"] < WEEKLY_RISK_SCORE_MIN:
        if not (
            weekly["trend_up"]
            or weekly["above_ema50"]
        ):
            return False, "HAFTALIK_TREND_ZAYIF"

    return True, "GECTI"


# =========================================================
# ATR RISK SINIFLANDIRMASI
# =========================================================

def volatility_risk(atr_ratio):
    for limit, multiplier, label in RISK_LEVELS:
        if atr_ratio <= limit:
            return multiplier, label

    return 0.0, "ASIRI_OYNAK"


# =========================================================
# NET ODUL / RISK HESABI
# =========================================================

def calculate_net_reward_risk(price, atr_value):
    if price <= 0 or atr_value <= 0:
        return 0.0, 0.0, 0.0, 0.0

    entry_price = price * (1 + SLIPPAGE_RATE)

    stop_distance = min(
        ATR_STOP_MULTIPLIER * atr_value,
        entry_price * MAX_STOP_PERCENT
    )

    target_distance = min(
        ATR_TARGET_MULTIPLIER * atr_value,
        entry_price * MAX_TARGET_PERCENT
    )

    stop = entry_price - stop_distance
    target = entry_price + target_distance

    if stop <= 0 or stop_distance <= 0 or target_distance <= 0:
        return 0.0, stop, target, 0.0

    estimated_entry = entry_price * (1 + FEE_RATE)

    estimated_stop_exit = (
        stop * (1 - SLIPPAGE_RATE) * (1 - FEE_RATE)
    )

    estimated_target_exit = (
        target * (1 - SLIPPAGE_RATE) * (1 - FEE_RATE)
    )

    net_risk = estimated_entry - estimated_stop_exit
    net_reward = estimated_target_exit - estimated_entry

    ratio = (
        net_reward / net_risk
        if net_risk > 0 else 0.0
    )

    return ratio, stop, target, entry_price


# =========================================================
# COIN ANALIZI
# =========================================================

def evaluate_symbol(symbol, raw_price, usdt_try):
    try:
        daily_candles = get_klines(symbol, "1d", 120)
        four_hour_candles = get_klines(symbol, "4h", 120)
        weekly_candles = get_klines(symbol, "1w", 120)

        daily = analyze(daily_candles)
        four_hour = analyze(four_hour_candles)
        weekly = analyze(weekly_candles)

        if daily is None or four_hour is None or weekly is None:
            return None

        conversion = (
            usdt_try if symbol.endswith("USDT")
            else 1.0
        )

        price_try = raw_price * conversion
        daily_atr_try = daily["atr"] * conversion
        four_hour_atr_try = four_hour["atr"] * conversion

        daily_atr_ratio = (
            daily_atr_try / price_try
            if price_try > 0 else 0.0
        )

        four_hour_atr_ratio = (
            four_hour_atr_try / price_try
            if price_try > 0 else 0.0
        )

        weekly_ok, weekly_reason = weekly_risk_check(weekly)

        risk_multiplier, volatility_label = volatility_risk(
            four_hour_atr_ratio
        )

        reasons = []

        if is_blocked_base(base_asset(symbol)):
            reasons.append("STABLECOIN_VEYA_KALDIRACLI")

        if not weekly_ok:
            reasons.append("HAFTALIK_RISK")

        if daily["buy_score"] < DAILY_BUY_SCORE_MIN:
            reasons.append("GUNLUK_PUAN")

        if four_hour["buy_score"] < FOUR_HOUR_BUY_SCORE_MIN:
            reasons.append("4_SAATLIK_TREND")

        if not MIN_ENTRY_RSI <= four_hour["rsi"] <= MAX_ENTRY_RSI:
            reasons.append("4_SAAT_RSI")

        if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
            reasons.append("4_SAAT_HACIM")

        trend_confirmation = (
            four_hour["close"] > four_hour["ema20"]
            and (
                four_hour["trend_up"]
                or four_hour["above_ema50"]
            )
        )

        if not trend_confirmation:
            reasons.append("4_SAAT_TREND_ONAYI")

        extension = (
            four_hour["close"] / four_hour["ema20"] - 1.0
        ) if four_hour["ema20"] > 0 else 0.0

        if extension > 0.035:
            reasons.append("FIYAT_ASIRI_UZAK")

        if (
            price_try <= 0
            or four_hour_atr_try <= 0
            or daily_atr_try <= 0
        ):
            reasons.append("FIYAT_ATR")

        if (
            daily_atr_ratio > MAX_ATR_PERCENT
            or four_hour_atr_ratio > MAX_4H_ATR_PERCENT
        ):
            reasons.append("ASIRI_OYNAKLIK")

        combined_raw = (
            daily["buy_score"] * DAILY_WEIGHT
            + four_hour["buy_score"] * FOUR_HOUR_WEIGHT
            + weekly["buy_score"] * WEEKLY_WEIGHT
        )

        weekly_penalty = 0.0

        if weekly["sell_score"] >= 90:
            weekly_penalty += WEEKLY_SELL_PENALTY
        elif not weekly_ok:
            weekly_penalty += WEEKLY_WEAK_PENALTY

        combined_score = combined_raw - weekly_penalty

        volatility_penalty = 0.0

        if (
            daily_atr_ratio > 0.060
            or four_hour_atr_ratio > 0.030
        ):
            volatility_penalty = VOLATILITY_SCORE_PENALTY
            combined_score -= volatility_penalty

        combined_score = max(
            0.0,
            min(100.0, combined_score)
        )

        # 7.2: Net odul/risk sinyale dahil edildi.
        net_reward_risk, estimated_stop, estimated_target, estimated_entry = (
            calculate_net_reward_risk(
                price_try,
                four_hour_atr_try
            )
        )

        if net_reward_risk < MIN_NET_REWARD_RISK:
            reasons.append("NET_ODUL_RISK")

        if combined_score < COMBINED_BUY_SCORE_MIN:
            reasons.append("BIRLESIK_PUAN")

        buy_signal = len(reasons) == 0

        sell_signal = (
            daily["sell_score"] >= 90
            or weekly["sell_score"] >= 90
            or (
                four_hour["sell_score"] >= SELL_SCORE_MIN
                and four_hour["close"] < four_hour["ema20"]
            )
        )

        return {
            "price": price_try,
            "atr": four_hour_atr_try,
            "daily_atr": daily_atr_try,
            "atr_ratio": four_hour_atr_ratio,
            "daily_atr_ratio": daily_atr_ratio,
            "daily": daily,
            "four_hour": four_hour,
            "weekly": weekly,
            "weekly_ok": weekly_ok,
            "weekly_reason": weekly_reason,
            "risk_multiplier": risk_multiplier,
            "volatility_label": volatility_label,
            "volatility_penalty": volatility_penalty,
            "weekly_penalty": weekly_penalty,
            "ema20_extension": extension,
            "combined_raw": combined_raw,
            "net_reward_risk": net_reward_risk,
            "estimated_stop": estimated_stop,
            "estimated_target": estimated_target,
            "estimated_entry": estimated_entry,
            "daily_signal": daily["buy_score"] >= DAILY_BUY_SCORE_MIN,
            "buy_signal": buy_signal,
            "combined_score": combined_score,
            "sell_signal": sell_signal,
            "daily_reasons": reasons,
            "primary_rejection": reasons[0] if reasons else ""
        }

    except Exception as exc:
        print(f"{symbol} analiz hatasi: {exc}")
        return None


# =========================================================
# DURUM DOSYASI
# =========================================================

def new_state():
    start = now()

    return {
        "version": VERSION,
        "status": "running",
        "started": start.isoformat(),
        "initial_balance": STARTING_BALANCE,
        "cash": STARTING_BALANCE,
        "positions": {},
        "trades": [],
        "cooldowns": {},
        "shadow_active": {},
        "shadow_history": [],
        "daily_date": start.date().isoformat(),
        "daily_start_equity": STARTING_BALANCE,
        "last_report": None,
        "scan_count": 0
    }


def save_state(state):
    temp = STATE_FILE + ".tmp"

    with open(temp, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2
        )

    os.replace(temp, STATE_FILE)


def load_state():
    if not os.path.exists(STATE_FILE):
        state = new_state()
        save_state(state)
        return state

    with open(STATE_FILE, "r", encoding="utf-8") as file:
        state = json.load(file)

    required = {
        "cash",
        "positions",
        "trades",
        "cooldowns",
        "daily_date",
        "daily_start_equity",
        "scan_count"
    }

    if not required.issubset(state):
        raise ValueError(
            "Durum dosyasi eksik. Dosya sifirlanmadi."
        )

    if not isinstance(state["positions"], dict):
        raise ValueError("Pozisyon verisi gecersiz.")

    if not isinstance(state["trades"], list):
        raise ValueError("Islem gecmisi gecersiz.")

    if not isinstance(state["cooldowns"], dict):
        raise ValueError("Cooldown verisi gecersiz.")

    state["version"] = VERSION
    state["status"] = "running"

    state.setdefault("started", iso_now())
    state.setdefault("initial_balance", STARTING_BALANCE)
    state.setdefault("last_report", None)
    state.setdefault("shadow_active", {})
    state.setdefault("shadow_history", [])

    if not isinstance(state["shadow_active"], dict):
        state["shadow_active"] = {}

    if not isinstance(state["shadow_history"], list):
        state["shadow_history"] = []

    for record in state["shadow_active"].values():
        record.setdefault("snapshots", {})
        record.setdefault("missed_horizons", [])
        record.setdefault("converted_to_buy", False)
        record.setdefault("converted_at", None)
        record.setdefault("converted_to_position", False)
        record.setdefault("status", "IZLENIYOR")
        record.setdefault("reasons", [])
        record.setdefault("score", 0)

    for symbol, pos in state["positions"].items():
        entry = float(pos.get("entry", 0))

        pos.setdefault("peak_price", entry)
        pos.setdefault("last_price", entry)
        pos.setdefault("stop", entry * 0.95)
        pos.setdefault("target", entry * 1.05)
        pos.setdefault("entry_fee", 0)
        pos.setdefault("entry_slippage", 0)
        pos.setdefault("risk_multiplier", 1.0)
        pos.setdefault("volatility_label", "ESKI_POZISYON")
        pos.setdefault("entry_atr_ratio", 0.02)
        pos.setdefault("net_reward_risk", 0.0)

    return state


# =========================================================
# PORTFOY
# =========================================================

def equity(state, current_prices):
    total = float(state["cash"])

    for symbol, pos in state["positions"].items():
        price = current_prices.get(
            symbol,
            pos.get("last_price", pos["entry"])
        )

        liquidation = (
            price
            * (1 - SLIPPAGE_RATE)
            * (1 - FEE_RATE)
        )

        total += pos["quantity"] * liquidation

    return total


# =========================================================
# GUNLUK ZARAR KONTROLU
# =========================================================

def daily_loss_percent(state, current_prices):
    today = now().date().isoformat()

    if state["daily_date"] != today:
        state["daily_date"] = today
        state["daily_start_equity"] = equity(
            state,
            current_prices
        )

    start = float(state["daily_start_equity"])

    if start <= 0:
        return 0.0

    current = equity(state, current_prices)
    loss = max(0.0, (start - current) / start)

    return loss * 100


def daily_loss_limit_reached(state, current_prices):
    return (
        daily_loss_percent(state, current_prices)
        >= MAX_DAILY_LOSS * 100
    )


# =========================================================
# NET KAR HEDEFI ICIN STOP FIYATI
# =========================================================

def price_for_net_gain(entry, desired_gain):
    denominator = (
        (1 - SLIPPAGE_RATE)
        * (1 - FEE_RATE)
    )

    if denominator <= 0:
        return entry

    return (
        entry
        * (1 + FEE_RATE)
        * (1 + desired_gain)
        / denominator
    )


# =========================================================
# SANAL POZISYON KAPAT
# =========================================================

def close_position(state, symbol, market_price, reason):
    pos = state["positions"].get(symbol)

    if not pos:
        return None

    exit_price = market_price * (1 - SLIPPAGE_RATE)
    gross = pos["quantity"] * exit_price
    exit_fee = gross * FEE_RATE
    net_value = gross - exit_fee

    state["cash"] += net_value
    pnl = net_value - pos["cost"]

    trade = {
        "symbol": symbol,
        "entry": pos["entry"],
        "exit": exit_price,
        "quantity": pos["quantity"],
        "cost": pos["cost"],
        "pnl": pnl,
        "pnl_percent": (
            100 * pnl / pos["cost"]
            if pos["cost"] else 0
        ),
        "entry_fee": pos.get("entry_fee", 0),
        "exit_fee": exit_fee,
        "reason": reason,
        "opened": pos.get("opened"),
        "closed": iso_now(),
        "entry_score": pos.get("entry_score", 0),
        "risk_multiplier": pos.get("risk_multiplier", 1.0),
        "volatility_label": pos.get(
            "volatility_label",
            "BILINMIYOR"
        ),
        "net_reward_risk": pos.get(
            "net_reward_risk",
            0.0
        )
    }

    state["trades"].append(trade)

    state["cooldowns"][base_asset(symbol)] = (
        now() + timedelta(hours=REENTRY_WAIT_HOURS)
    ).isoformat()

    del state["positions"][symbol]

    return trade


def already_holding_base(state, symbol):
    wanted = base_asset(symbol)

    return any(
        base_asset(held) == wanted
        for held in state["positions"]
    )


# =========================================================
# ACIK POZISYONLARI YONET
# =========================================================

def manage_positions(state, current_prices, market):
    messages = []

    for symbol in list(state["positions"]):
        pos = state["positions"][symbol]
        price = current_prices.get(symbol)

        if price is None or price <= 0:
            continue

        entry = float(pos["entry"])
        pos["last_price"] = price

        pos["peak_price"] = max(
            float(pos.get("peak_price", entry)),
            price
        )

        gain = price / entry - 1.0
        peak_gain = pos["peak_price"] / entry - 1.0

        if peak_gain >= PROFIT_LOCK_1_ACTIVATION:
            lock_stop = price_for_net_gain(
                entry,
                PROFIT_LOCK_1_LEVEL
            )

            pos["stop"] = max(
                float(pos["stop"]),
                lock_stop
            )

        if peak_gain >= PROFIT_LOCK_2_ACTIVATION:
            lock_stop = price_for_net_gain(
                entry,
                PROFIT_LOCK_2_LEVEL
            )

            pos["stop"] = max(
                float(pos["stop"]),
                lock_stop
            )

        if peak_gain >= TRAILING_ACTIVATION:
            atr_ratio = float(
                pos.get("entry_atr_ratio", 0.02)
            )

            trail_distance = max(
                TRAILING_DISTANCE_MIN,
                min(
                    TRAILING_DISTANCE_MAX,
                    atr_ratio * 0.75
                )
            )

            if peak_gain >= TRAILING_TIGHTEN_ACTIVATION:
                trail_distance = min(
                    trail_distance,
                    TRAILING_TIGHT_DISTANCE
                )

            trailing_stop = (
                pos["peak_price"]
                * (1.0 - trail_distance)
            )

            pos["stop"] = max(
                float(pos["stop"]),
                trailing_stop
            )

        item = market.get(symbol, {})
        sell_signal = item.get("sell_signal", False)

        reason = None

        if price <= float(pos["stop"]):
            reason = (
                "KADEMELI KAR KORUMA STOPU"
                if peak_gain >= PROFIT_LOCK_1_ACTIVATION
                else "ATR STOP"
            )

        elif price >= float(pos["target"]):
            reason = "HEDEF"

        elif sell_signal and gain <= SELL_SIGNAL_MAX_GAIN:
            reason = "ONAYLI SAT SINYALI"

        if reason:
            trade = close_position(
                state,
                symbol,
                price,
                reason
            )

            if trade:
                messages.append(
                    f"SANAL SATIS: {symbol}\n"
                    f"Cikis: {trade['exit']:.8f} TL\n"
                    f"Net K/Z: {trade['pnl']:+.2f} TL "
                    f"(%{trade['pnl_percent']:+.2f})\n"
                    f"Neden: {reason}\n"
                    "Komisyon ve kayma dahil."
                )

    return messages


# =========================================================
# GOLGE SINYAL YARDIMCILARI
# =========================================================

def finish_shadow_record(record, current_price, reason):
    entry_price = float(
        record.get("entry_price", 0)
    )

    if entry_price <= 0:
        return None

    result = dict(record)
    result["completed"] = iso_now()
    result["completion_reason"] = reason
    result["final_price"] = current_price
    result["final_change_percent"] = (
        (current_price / entry_price) - 1
    ) * 100

    return result


def trim_shadow_history(history):
    if len(history) > SHADOW_HISTORY_LIMIT:
        del history[:-SHADOW_HISTORY_LIMIT]


# =========================================================
# GOLGE SINYAL EKLE
# =========================================================

def add_shadow_candidates(state, market):
    active = state.setdefault("shadow_active", {})
    added = []

    candidates = sorted(
        market.items(),
        key=lambda x: x[1]["combined_score"],
        reverse=True
    )

    for symbol, item in candidates:
        if len(active) >= SHADOW_MAX_ACTIVE:
            break

        if item["buy_signal"]:
            continue

        if symbol in active or symbol in state["positions"]:
            continue

        if is_blocked_base(base_asset(symbol)):
            continue

        score = item["combined_score"]
        reasons = item["daily_reasons"]

        if score < SHADOW_SCORE_MIN:
            continue

        if len(reasons) == 0:
            continue

        if len(reasons) > SHADOW_MAX_REJECTIONS:
            continue

        price = item["price"]

        if price <= 0:
            continue

        record = {
            "symbol": symbol,
            "created": iso_now(),
            "entry_price": price,
            "last_observed_price": price,
            "score": score,
            "score_band": score_band(score),
            "daily_score": item["daily"]["buy_score"],
            "four_hour_score": item["four_hour"]["buy_score"],
            "weekly_score": item["weekly"]["buy_score"],
            "daily_atr_percent": (
                item["daily_atr_ratio"] * 100
            ),
            "four_hour_atr_percent": (
                item["atr_ratio"] * 100
            ),
            "volume_ratio": item["four_hour"]["volume_ratio"],
            "risk_label": item["volatility_label"],
            "net_reward_risk": item.get(
                "net_reward_risk",
                0.0
            ),
            "reasons": list(reasons),
            "snapshots": {},
            "missed_horizons": [],
            "converted_to_buy": False,
            "converted_at": None,
            "converted_to_position": False,
            "status": "IZLENIYOR"
        }

        active[symbol] = record
        added.append(record)

    return added


# =========================================================
# GOLGE SINYAL GUNCELLE
# =========================================================

def update_shadow_candidates(state, current_prices, market):
    active = state.setdefault("shadow_active", {})
    history = state.setdefault("shadow_history", [])
    completed_symbols = []

    for symbol, record in list(active.items()):
        created = parse_datetime(
            record.get("created")
        )

        if created is None:
            completed_symbols.append(symbol)
            continue

        elapsed_hours = (
            now() - created
        ).total_seconds() / 3600.0

        entry_price = float(
            record.get("entry_price", 0)
        )

        if entry_price <= 0:
            completed_symbols.append(symbol)
            continue

        current_price = current_prices.get(symbol)

        if current_price is None or current_price <= 0:
            if elapsed_hours >= SHADOW_MAX_AGE_HOURS:
                fallback_price = float(
                    record.get(
                        "last_observed_price",
                        entry_price
                    )
                )

                result = finish_shadow_record(
                    record,
                    fallback_price,
                    "48_SAAT_SURE_DOLDU_FIYAT_VERISI_YOK"
                )

                if result:
                    result["status"] = "SURE_DOLDU_FIYAT_EKSIK"
                    history.append(result)

                completed_symbols.append(symbol)

            continue

        record["last_observed_price"] = current_price

        record.setdefault("snapshots", {})
        record.setdefault("missed_horizons", [])
        record.setdefault("converted_to_buy", False)
        record.setdefault("converted_at", None)
        record.setdefault("converted_to_position", False)
        record.setdefault("reasons", [])

        current_analysis = market.get(symbol)

        if (
            current_analysis
            and current_analysis.get("buy_signal")
        ):
            if not record["converted_to_buy"]:
                record["converted_to_buy"] = True
                record["converted_at"] = iso_now()
                record["status"] = (
                    "AL_SINYALINE_DONUSTU_OLCUM_SURUYOR"
                )

        for horizon in SHADOW_HORIZONS:
            key = str(horizon)

            if (
                key in record["snapshots"]
                or horizon in record["missed_horizons"]
            ):
                continue

            if elapsed_hours >= horizon:
                delay_minutes = (
                    elapsed_hours - horizon
                ) * 60.0

                if delay_minutes <= SHADOW_SNAPSHOT_GRACE_MINUTES:
                    change = (
                        current_price / entry_price - 1.0
                    ) * 100.0

                    record["snapshots"][key] = {
                        "price": current_price,
                        "change_percent": change,
                        "recorded": iso_now(),
                        "actual_elapsed_hours": round(
                            elapsed_hours,
                            3
                        ),
                        "delay_minutes": round(
                            delay_minutes,
                            1
                        ),
                        "on_time": True
                    }

                else:
                    record["missed_horizons"].append(horizon)

        all_horizons_resolved = all(
            str(h) in record["snapshots"]
            or h in record["missed_horizons"]
            for h in SHADOW_HORIZONS
        )

        if (
            all_horizons_resolved
            and elapsed_hours >= 24
        ):
            result = finish_shadow_record(
                record,
                current_price,
                "24_SAAT_OLCUM_TAMAMLANDI"
            )

            if result:
                result["status"] = "TAMAMLANDI"
                history.append(result)

            completed_symbols.append(symbol)

        elif elapsed_hours >= SHADOW_MAX_AGE_HOURS:
            result = finish_shadow_record(
                record,
                current_price,
                "48_SAAT_SURE_DOLDU_EKSIK_OLCUM_OLABILIR"
            )

            if result:
                result["status"] = "SURE_DOLDU"
                history.append(result)

            completed_symbols.append(symbol)

    for symbol in completed_symbols:
        active.pop(symbol, None)

    trim_shadow_history(history)


# =========================================================
# GOLGE ISTATISTIKLERI
# =========================================================

def shadow_statistics(history):
    result = {}

    for horizon in SHADOW_HORIZONS:
        changes = []
        delays = []
        missed = 0

        for record in history:
            snapshot = record.get(
                "snapshots",
                {}
            ).get(str(horizon))

            if (
                snapshot is not None
                and snapshot.get("on_time", True)
            ):
                changes.append(
                    float(snapshot["change_percent"])
                )

                delays.append(
                    float(snapshot.get("delay_minutes", 0))
                )

            elif horizon in record.get(
                "missed_horizons",
                []
            ):
                missed += 1

        result[horizon] = {
            "count": len(changes),
            "positive": sum(x > 0 for x in changes),
            "negative": sum(x < 0 for x in changes),
            "zero": sum(x == 0 for x in changes),
            "average": (
                sum(changes) / len(changes)
                if changes else 0.0
            ),
            "best": max(changes) if changes else 0.0,
            "worst": min(changes) if changes else 0.0,
            "average_delay": (
                sum(delays) / len(delays)
                if delays else 0.0
            ),
            "missed": missed
        }

    return result


# =========================================================
# PUAN GRUBU
# =========================================================

def score_band(score):
    for low, high, label in SCORE_BANDS:
        if low <= score <= high:
            return label

    return "DIGER"


def score_band_statistics(history, horizon):
    groups = {}

    for _, _, label in SCORE_BANDS:
        groups[label] = []

    for record in history:
        band = record.get(
            "score_band",
            score_band(float(record.get("score", 0)))
        )

        snapshot = record.get(
            "snapshots",
            {}
        ).get(str(horizon))

        if snapshot is None:
            continue

        if not snapshot.get("on_time", True):
            continue

        if band not in groups:
            continue

        groups[band].append(
            float(snapshot["change_percent"])
        )

    result = {}

    for band, values in groups.items():
        count = len(values)

        result[band] = {
            "count": count,
            "positive": sum(x > 0 for x in values),
            "negative": sum(x < 0 for x in values),
            "win_rate": (
                100 * sum(x > 0 for x in values) / count
                if count else 0.0
            ),
            "average": (
                sum(values) / count
                if count else 0.0
            )
        }

    return result


# =========================================================
# FILTRE BASARI ANALIZI
# =========================================================

def filter_shadow_statistics(history, horizon):
    result = {}

    for key in REJECTION_KEYS:
        result[key] = {
            "count": 0,
            "positive": 0,
            "negative": 0,
            "average": 0.0,
            "values": []
        }

    for record in history:
        snapshot = record.get(
            "snapshots",
            {}
        ).get(str(horizon))

        if snapshot is None:
            continue

        if not snapshot.get("on_time", True):
            continue

        change = float(
            snapshot["change_percent"]
        )

        reasons = set(
            record.get("reasons", [])
        )

        for reason in reasons:
            if reason not in result:
                continue

            result[reason]["count"] += 1

            if change > 0:
                result[reason]["positive"] += 1
            elif change < 0:
                result[reason]["negative"] += 1

            result[reason]["values"].append(change)

    for key, item in result.items():
        values = item.pop("values")

        item["average"] = (
            sum(values) / len(values)
            if values else 0.0
        )

    return result


# =========================================================
# YENI SANAL POZISYON AC
# =========================================================

def open_positions(state, market, current_prices):
    messages = []

    if daily_loss_limit_reached(
        state,
        current_prices
    ):
        return messages

    candidates = sorted(
        market.items(),
        key=lambda x: (
            x[1]["combined_score"],
            x[1]["four_hour"]["buy_score"],
            x[1]["daily"]["buy_score"],
            x[1]["four_hour"]["volume_ratio"]
        ),
        reverse=True
    )

    for symbol, item in candidates:
        if len(state["positions"]) >= MAX_POSITIONS:
            break

        if symbol in state["positions"]:
            continue

        if not item["buy_signal"]:
            continue

        if already_holding_base(state, symbol):
            continue

        base = base_asset(symbol)

        if is_blocked_base(base):
            continue

        cooldown = state["cooldowns"].get(base)

        cooldown_time = (
            parse_datetime(cooldown)
            if cooldown else None
        )

        if cooldown_time and now() < cooldown_time:
            continue

        market_price = item["price"]
        atr_value = item["atr"]

        if market_price <= 0 or atr_value <= 0:
            continue

        if item["atr_ratio"] > MAX_4H_ATR_PERCENT:
            continue

        if item["daily_atr_ratio"] > MAX_ATR_PERCENT:
            continue

        if (
            item["four_hour"]["volume_ratio"]
            < MIN_VOLUME_RATIO
        ):
            continue

        if item.get("ema20_extension", 0.0) > 0.035:
            continue

        risk_multiplier = item["risk_multiplier"]

        if risk_multiplier <= 0:
            continue

        net_reward_risk = item.get(
            "net_reward_risk",
            0.0
        )

        if net_reward_risk < MIN_NET_REWARD_RISK:
            continue

        entry_price = market_price * (
            1 + SLIPPAGE_RATE
        )

        stop_distance = min(
            ATR_STOP_MULTIPLIER * atr_value,
            entry_price * MAX_STOP_PERCENT
        )

        target_distance = min(
            ATR_TARGET_MULTIPLIER * atr_value,
            entry_price * MAX_TARGET_PERCENT
        )

        stop = entry_price - stop_distance
        target = entry_price + target_distance

        if (
            stop <= 0
            or stop_distance <= 0
            or target_distance <= 0
        ):
            continue

        current_equity = equity(
            state,
            current_prices
        )

        base_risk_budget = (
            current_equity * RISK_PER_TRADE
        )

        risk_budget = (
            base_risk_budget * risk_multiplier
        )

        unit_risk = (
            stop_distance
            + entry_price * (
                2 * FEE_RATE + 2 * SLIPPAGE_RATE
            )
        )

        if unit_risk <= 0:
            continue

        risk_quantity = risk_budget / unit_risk

        risk_allocation = (
            risk_quantity
            * entry_price
            * (1 + FEE_RATE)
        )

        allocation = min(
            MAX_TRADE_VALUE,
            risk_allocation,
            state["cash"]
        )

        if allocation < MIN_TRADE_VALUE:
            continue

        quantity = (
            allocation
            / (entry_price * (1 + FEE_RATE))
        )

        gross_cost = quantity * entry_price
        entry_fee = gross_cost * FEE_RATE
        cost = gross_cost + entry_fee

        if cost > state["cash"]:
            continue

        state["cash"] -= cost

        state["positions"][symbol] = {
            "entry": entry_price,
            "quantity": quantity,
            "cost": cost,
            "entry_fee": entry_fee,
            "entry_slippage": (
                (entry_price - market_price) * quantity
            ),
            "stop": stop,
            "target": target,
            "peak_price": entry_price,
            "last_price": market_price,
            "opened": iso_now(),
            "entry_score": item["combined_score"],
            "risk_multiplier": risk_multiplier,
            "volatility_label": item["volatility_label"],
            "risk_budget": risk_budget,
            "entry_atr_ratio": item["atr_ratio"],
            "net_reward_risk": net_reward_risk
        }

        shadow = state.get(
            "shadow_active",
            {}
        ).get(symbol)

        if shadow:
            shadow["converted_to_position"] = True
            shadow["converted_to_buy"] = True
            shadow["converted_at"] = (
                shadow.get("converted_at")
                or iso_now()
            )

            shadow["status"] = (
                "SANAL_POZISYONA_DONUSTU_OLCUM_SURUYOR"
            )

        messages.append(
            f"SANAL ALIM: {symbol}\n"
            f"Alis: {entry_price:.8f} TL\n"
            f"Tutar: {cost:.2f} TL\n"
            f"Birlesik puan: {item['combined_score']:.1f}/100\n"
            f"Gunluk puan: {item['daily']['buy_score']}/100\n"
            f"4 saatlik puan: {item['four_hour']['buy_score']}/100\n"
            f"Haftalik puan: {item['weekly']['buy_score']}/100\n"
            f"4 saatlik RSI: {item['four_hour']['rsi']:.1f}\n"
            f"4 saatlik hacim: {item['four_hour']['volume_ratio']:.2f}x\n"
            f"Gunluk ATR: %{item['daily_atr_ratio'] * 100:.2f}\n"
            f"4 saatlik ATR: %{item['atr_ratio'] * 100:.2f}\n"
            f"Oynaklik: {item['volatility_label']}\n"
            f"Risk carpani: {risk_multiplier:.2f}\n"
            f"Risk butcesi: {risk_budget:.2f} TL\n"
            f"Net odul/risk: {net_reward_risk:.2f}x\n"
            f"Stop: {stop:.8f} TL\n"
            f"Hedef: {target:.8f} TL\n"
            "Komisyon ve kayma dahil.\n"
            "GERCEK EMIR: KAPALI"
        )

    return messages


# =========================================================
# TARAMA
# =========================================================

def scan(existing_symbols=None):
    existing_symbols = existing_symbols or set()

    usdt_try = get_usdt_try_rate()

    symbols, raw_prices = get_symbols(
        usdt_try,
        existing_symbols
    )

    current_prices = convert_prices_to_try(
        raw_prices,
        usdt_try
    )

    market = {}

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as pool:

        futures = {
            pool.submit(
                evaluate_symbol,
                symbol,
                raw_prices[symbol],
                usdt_try
            ): symbol
            for symbol in symbols
            if symbol in raw_prices
        }

        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]

            try:
                result = future.result()

                if result:
                    market[symbol] = result

            except Exception as exc:
                print(
                    f"{symbol} gorev hatasi: {exc}"
                )

    return symbols, market, current_prices


# =========================================================
# ELEME NEDENLERI
# =========================================================

def rejection_report(market):
    counts = {
        key: 0
        for key in REJECTION_KEYS
    }

    for item in market.values():
        for reason in set(
            item.get("daily_reasons", [])
        ):
            if reason in counts:
                counts[reason] += 1

    return counts


def rejection_text(item):
    reasons = item.get("daily_reasons", [])

    if not reasons:
        return "FILTRELER GECTI"

    labels = {
        "HAFTALIK_RISK": "Haftalik risk onayi",
        "FIYAT_ASIRI_UZAK": "EMA20'den fazla uzak",
        "GUNLUK_PUAN": "Gunluk puan",
        "4_SAATLIK_TREND": "4 saatlik puan",
        "4_SAAT_RSI": "RSI araligi",
        "4_SAAT_HACIM": "Hacim",
        "4_SAAT_TREND_ONAYI": "Trend onayi",
        "FIYAT_ATR": "Fiyat/ATR verisi",
        "ASIRI_OYNAKLIK": "Asiri oynaklik",
        "STABLECOIN_VEYA_KALDIRACLI": "Stablecoin/kaldiracli",
        "NET_ODUL_RISK": "Net odul/risk",
        "BIRLESIK_PUAN": "Birlesik puan"
    }

    return ", ".join(
        labels.get(reason, reason)
        for reason in reasons
    )


# =========================================================
# PERFORMANS ISTATISTIKLERI
# =========================================================

def performance_stats(trades):
    wins = [
        float(t.get("pnl", 0))
        for t in trades
        if float(t.get("pnl", 0)) > 0
    ]

    losses = [
        float(t.get("pnl", 0))
        for t in trades
        if float(t.get("pnl", 0)) < 0
    ]

    total_profit = sum(wins)
    total_loss = abs(sum(losses))
    count = len(trades)

    win_rate = (
        100 * len(wins) / count
        if count else 0.0
    )

    avg_win = (
        total_profit / len(wins)
        if wins else 0.0
    )

    avg_loss = (
        sum(losses) / len(losses)
        if losses else 0.0
    )

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else (
            float("inf")
            if total_profit > 0
            else 0.0
        )
    )

    expectancy = (
        sum(
            float(t.get("pnl", 0))
            for t in trades
        ) / count
        if count else 0.0
    )

    return {
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "realized_pnl": sum(
            float(t.get("pnl", 0))
            for t in trades
        )
    }


def commission_summary(state):
    total = 0.0

    for trade in state["trades"]:
        total += float(
            trade.get("entry_fee", 0)
        )

        total += float(
            trade.get("exit_fee", 0)
        )

    for pos in state["positions"].values():
        total += float(
            pos.get("entry_fee", 0)
        )

    return total


# =========================================================
# RAPOR YARDIMCILARI
# =========================================================

def make_distribution_text(counts):
    return "\n".join(
        f"{key}: {amount}"
        for key, amount in counts.items()
    )


def shadow_band_text(history, horizon):
    stats = score_band_statistics(
        history,
        horizon
    )

    lines = []

    for _, _, label in SCORE_BANDS:
        item = stats[label]

        lines.append(
            f"{label}: {item['count']} olcum | "
            f"Kazanma %{item['win_rate']:.1f} | "
            f"Ortalama %{item['average']:+.2f}"
        )

    return "\n".join(lines)


def filter_audit_text(history, horizon):
    stats = filter_shadow_statistics(
        history,
        horizon
    )

    rows = []

    for key, item in stats.items():
        if item["count"] == 0:
            continue

        win_rate = (
            100 * item["positive"] / item["count"]
        )

        rows.append((
            item["count"],
            f"{key}: {item['count']} aday | "
            f"Pozitif {item['positive']} | "
            f"Negatif {item['negative']} | "
            f"Kazanma %{win_rate:.1f} | "
            f"Ort. %{item['average']:+.2f}"
        ))

    rows.sort(
        key=lambda x: x[0],
        reverse=True
    )

    return "\n".join(
        text for _, text in rows[:8]
    ) if rows else "Henuz yeterli filtre verisi yok."


# =========================================================
# RAPOR
# =========================================================

def report(state, symbols, market, current_prices):
    value = equity(
        state,
        current_prices
    )

    trades = state["trades"]
    stats = performance_stats(trades)

    initial_balance = float(
        state.get(
            "initial_balance",
            STARTING_BALANCE
        )
    )

    daily_candidates = sum(
        item["daily"]["buy_score"] >= DAILY_BUY_SCORE_MIN
        for item in market.values()
    )

    four_hour_candidates = sum(
        item["four_hour"]["buy_score"] >= FOUR_HOUR_BUY_SCORE_MIN
        for item in market.values()
    )

    weekly_strong = sum(
        item["weekly"]["buy_score"] >= 60
        for item in market.values()
    )

    weekly_approved = sum(
        item["weekly_ok"]
        for item in market.values()
    )

    combined = sum(
        item["buy_signal"]
        for item in market.values()
    )

    daily_missing_watch = sum(
        item["daily"]["buy_score"] < DAILY_BUY_SCORE_MIN
        and item["combined_score"] >= WATCHLIST_SCORE_MIN
        and item["four_hour"]["buy_score"] >= FOUR_HOUR_BUY_SCORE_MIN
        for item in market.values()
    )

    volatility_counts = {
        "NORMAL": 0,
        "ORTA": 0,
        "YUKSEK": 0,
        "COK YUKSEK": 0,
        "ASIRI_OYNAK": 0
    }

    for item in market.values():
        label = item.get("volatility_label", "")

        if label in volatility_counts:
            volatility_counts[label] += 1

    daily_atr_counts = {
        "0-3": 0,
        "3-5": 0,
        "5-7.5": 0,
        "7.5-10": 0,
        "10+": 0
    }

    four_hour_atr_counts = {
        "0-1.5": 0,
        "1.5-2.5": 0,
        "2.5-3.5": 0,
        "3.5-4.5": 0,
        "4.5-5.5": 0,
        "5.5+": 0
    }

    for item in market.values():
        d = item["daily_atr_ratio"] * 100
        h = item["atr_ratio"] * 100

        if d < 3:
            daily_atr_counts["0-3"] += 1
        elif d < 5:
            daily_atr_counts["3-5"] += 1
        elif d < 7.5:
            daily_atr_counts["5-7.5"] += 1
        elif d <= 10:
            daily_atr_counts["7.5-10"] += 1
        else:
            daily_atr_counts["10+"] += 1

        if h < 1.5:
            four_hour_atr_counts["0-1.5"] += 1
        elif h < 2.5:
            four_hour_atr_counts["1.5-2.5"] += 1
        elif h < 3.5:
            four_hour_atr_counts["2.5-3.5"] += 1
        elif h < 4.5:
            four_hour_atr_counts["3.5-4.5"] += 1
        elif h <= 5.5:
            four_hour_atr_counts["4.5-5.5"] += 1
        else:
            four_hour_atr_counts["5.5+"] += 1

    unrealized = 0.0
    position_lines = []

    for symbol, pos in state["positions"].items():
        price = current_prices.get(
            symbol,
            pos.get("last_price", pos["entry"])
        )

        liquidation = (
            price
            * (1 - SLIPPAGE_RATE)
            * (1 - FEE_RATE)
        )

        current_value = (
            pos["quantity"] * liquidation
        )

        pnl = current_value - pos["cost"]
        unrealized += pnl

        percent = (
            100 * pnl / pos["cost"]
            if pos["cost"] else 0.0
        )

        position_lines.append(
            f"{symbol}: {pnl:+.2f} TL "
            f"(%{percent:+.2f}) | "
            f"Fiyat: {price:.8f} TL | "
            f"Stop: {pos['stop']:.8f} | "
            f"Risk: {pos.get('volatility_label', 'BILINMIYOR')}"
        )

    positions_text = (
        "\n".join(position_lines)
        if position_lines
        else "Acik pozisyon yok."
    )

    watchlist = sorted(
        market.items(),
        key=lambda x: (
            x[1].get("combined_score", 0),
            x[1]["four_hour"]["buy_score"],
            x[1]["daily"]["buy_score"]
        ),
        reverse=True
    )

    watchlist_lines = []

    for symbol, item in watchlist:
        if item["buy_signal"]:
            label = "AL ADAYI"

        elif (
            item["daily"]["buy_score"] < DAILY_BUY_SCORE_MIN
            and item["combined_score"] >= WATCHLIST_SCORE_MIN
        ):
            label = "GUNLUK ONAY EKSIK"

        elif item["combined_score"] >= WATCHLIST_SCORE_MIN:
            label = "FILTRE EKSIK"

        else:
            continue

        watchlist_lines.append(
            f"{symbol}: {item['combined_score']:.1f}/100 | {label}\n"
            f"Gunluk {item['daily']['buy_score']} "
            f"| 4s {item['four_hour']['buy_score']} "
            f"| Haftalik {item['weekly']['buy_score']} "
            f"| Hacim {item['four_hour']['volume_ratio']:.2f}x\n"
            f"Gunluk ATR %{item['daily_atr_ratio'] * 100:.2f} "
            f"| 4s ATR %{item['atr_ratio'] * 100:.2f}\n"
            f"Risk {item['volatility_label']} "
            f"| Carpan {item['risk_multiplier']:.2f}\n"
            f"Net O/R {item.get('net_reward_risk', 0):.2f}x\n"
            f"EMA20 uzaklik %{item.get('ema20_extension', 0.0) * 100:.2f}\n"
            f"Engel: {rejection_text(item)}"
        )

        if len(watchlist_lines) >= WATCHLIST_LIMIT:
            break

    watchlist_text = (
        "\n".join(watchlist_lines)
        if watchlist_lines
        else "Izleme listesine uygun aday yok."
    )

    rejected = rejection_report(market)

    rejection_text_report = make_distribution_text(
        rejected
    )

    loss_percent = daily_loss_percent(
        state,
        current_prices
    )

    loss_limit = daily_loss_limit_reached(
        state,
        current_prices
    )

    risk_status = (
        "YENI ALIM DURDURULDU"
        if loss_limit
        else "AKTIF"
    )

    fees = commission_summary(state)

    pf_text = (
        "SINIRSIZ"
        if stats["profit_factor"] == float("inf")
        else f"{stats['profit_factor']:.2f}"
    )

    shadow_active = state.get(
        "shadow_active",
        {}
    )

    shadow_history = state.get(
        "shadow_history",
        []
    )

    shadow_stats = shadow_statistics(
        shadow_history
    )

    shadow_lines = []

    for horizon in SHADOW_HORIZONS:
        s = shadow_stats[horizon]

        shadow_lines.append(
            f"{horizon} saat: {s['count']} olcum | "
            f"Pozitif {s['positive']} | "
            f"Negatif {s['negative']} | "
            f"Ortalama %{s['average']:+.2f} | "
            f"En iyi %{s['best']:+.2f} | "
            f"En kotu %{s['worst']:+.2f} | "
            f"Ort. gecikme {s['average_delay']:.1f} dk | "
            f"Kacirilan olcum {s['missed']}"
        )

    shadow_stats_text = (
        "\n".join(shadow_lines)
        if shadow_lines
        else "Henuz tamamlanmis golge olcumu yok."
    )

    active_shadow_lines = []

    for symbol, record in sorted(
        shadow_active.items(),
        key=lambda x: x[1].get("score", 0),
        reverse=True
    )[:5]:

        created = parse_datetime(
            record.get("created")
        )

        elapsed = (
            (now() - created).total_seconds() / 3600
            if created else 0
        )

        current = current_prices.get(
            symbol,
            record["entry_price"]
        )

        change = (
            current / record["entry_price"] - 1
        ) * 100

        active_shadow_lines.append(
            f"{symbol}: {record['score']:.1f} puan | "
            f"Su an %{change:+.2f} | "
            f"{elapsed:.1f} saat izleniyor"
        )

    active_shadow_text = (
        "\n".join(active_shadow_lines)
        if active_shadow_lines
        else "Aktif golge adayi yok."
    )

    # Puan gruplarinin 24 saatlik sonuclari.
    band_text = shadow_band_text(
        shadow_history,
        24
    )

    # Hangi filtrelerin eledigi adaylarin sonraki performansi.
    filter_text = filter_audit_text(
        shadow_history,
        24
    )

    volatility_text = make_distribution_text(
        volatility_counts
    )

    daily_atr_text = make_distribution_text(
        daily_atr_counts
    )

    four_hour_atr_text = make_distribution_text(
        four_hour_atr_counts
    )

    return (
        f"MASA TARAYICI {VERSION} RAPORU\n"
        f"Saat: {now().strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"Taranan: {len(symbols)} | Analiz edilen: {len(market)}\n"
        "------------------------\n"
        f"Gunluk AL adayi: {daily_candidates}\n"
        f"4 saatlik guclu aday: {four_hour_candidates}\n"
        f"Haftalik guclu aday: {weekly_strong}\n"
        f"Haftalik risk onayi: {weekly_approved}\n"
        f"Birlesik AL sinyali: {combined}\n"
        f"Gunluk onayi eksik izleme: {daily_missing_watch}\n"
        "------------------------\n"
        "7.2 KARLILIK ODAKLI PUANLAMA:\n"
        f"Gunluk agirlik: %{DAILY_WEIGHT * 100:.0f}\n"
        f"4 saatlik agirlik: %{FOUR_HOUR_WEIGHT * 100:.0f}\n"
        f"Haftalik agirlik: %{WEEKLY_WEIGHT * 100:.0f}\n"
        f"Gunluk minimum: {DAILY_BUY_SCORE_MIN}\n"
        f"4 saatlik minimum: {FOUR_HOUR_BUY_SCORE_MIN}\n"
        f"4 saatlik RSI: {MIN_ENTRY_RSI}-{MAX_ENTRY_RSI}\n"
        f"Minimum hacim: {MIN_VOLUME_RATIO:.2f}x\n"
        f"Gunluk ATR ust siniri: %{MAX_ATR_PERCENT * 100:.2f}\n"
        f"4 saatlik ATR ust siniri: %{MAX_4H_ATR_PERCENT * 100:.2f}\n"
        f"Birlesik AL esigi: {COMBINED_BUY_SCORE_MIN}\n"
        f"Minimum net odul/risk: {MIN_NET_REWARD_RISK:.2f}x\n"
        "EMA20 fiyat uzama siniri: %3.50\n"
        "Net odul/risk: AL sinyalinden once kontrol edilir\n"
        "Net kar koruma: komisyon ve kayma dahil\n"
        "SAT sinyali: %1.0 ustu karda tek basina kapatmaz\n"
        "------------------------\n"
        "ATR RISK SINIFLANDIRMASI:\n"
        f"{volatility_text}\n"
        "------------------------\n"
        "GUNLUK ATR DAGILIMI:\n"
        f"{daily_atr_text}\n"
        "------------------------\n"
        "4 SAATLIK ATR DAGILIMI:\n"
        f"{four_hour_atr_text}\n"
        "------------------------\n"
        "EN GUCLU ADAYLAR:\n"
        f"{watchlist_text}\n"
        "------------------------\n"
        "GOLGE SINYAL TAKIBI:\n"
        f"Aktif golge adayi: {len(shadow_active)}\n"
        f"Tamamlanan golge kaydi: {len(shadow_history)}\n"
        f"{active_shadow_text}\n"
        "------------------------\n"
        "GOLGE SONUC OZETI:\n"
        f"{shadow_stats_text}\n"
        "------------------------\n"
        "PUAN GRUPLARINA GORE 24 SAATLIK SONUC:\n"
        f"{band_text}\n"
        "------------------------\n"
        "FILTRELERIN ELEDIGI ADAYLARIN 24 SAATLIK SONUCU:\n"
        f"{filter_text}\n"
        "------------------------\n"
        f"Sanal nakit: {state['cash']:.2f} TL\n"
        f"Portfoy: {value:.2f} TL\n"
        f"Toplam K/Z: {value - initial_balance:+.2f} TL\n"
        f"Acik pozisyon K/Z: {unrealized:+.2f} TL\n"
        f"Hesaplanan toplam komisyon: {fees:.4f} TL\n"
        "------------------------\n"
        f"GUNLUK ZARAR: %{loss_percent:.2f}\n"
        f"GUNLUK RISK DURUMU: {risk_status}\n"
        "------------------------\n"
        "ADAY ELEME ANALIZI:\n"
        f"{rejection_text_report}\n"
        "------------------------\n"
        f"Kapanan islem: {len(trades)}\n"
        f"Kazanan: {stats['wins']} | Kaybeden: {stats['losses']}\n"
        f"Kazanma orani: %{stats['win_rate']:.1f}\n"
        f"Ortalama kazanc: {stats['avg_win']:+.2f} TL\n"
        f"Ortalama kayip: {stats['avg_loss']:+.2f} TL\n"
        f"Kar faktoru: {pf_text}\n"
        f"Islem basi beklenen net: {stats['expectancy']:+.3f} TL\n"
        f"Gerceklesen toplam net K/Z: {stats['realized_pnl']:+.2f} TL\n"
        f"Acik pozisyon: {len(state['positions'])}\n"
        "------------------------\n"
        "ACIK POZISYONLAR:\n"
        f"{positions_text}\n"
        "------------------------\n"
        f"Tarama sayisi: {state['scan_count']}\n"
        "KOMISYON: DAHIL\n"
        "KAYMA: DAHIL\n"
        "GERCEK EMIR: KAPALI"
    )


# =========================================================
# ANA PROGRAM
# =========================================================

def main():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Guvenlik: Gercek emir sistemi kapali tutulmalidir."
        )

    state = None

    try:
        state = load_state()

        existing_symbols = set(
            state["positions"].keys()
        )

        existing_symbols.update(
            state.get("shadow_active", {}).keys()
        )

        print(
            f"MASA TARAYICI {VERSION} BASLADI."
        )

        symbols, market, current_prices = scan(
            existing_symbols
        )

        state["scan_count"] = int(
            state.get("scan_count", 0)
        ) + 1

        state["status"] = "running"

        update_shadow_candidates(
            state,
            current_prices,
            market
        )

        added_shadows = add_shadow_candidates(
            state,
            market
        )

        daily_loss_percent(
            state,
            current_prices
        )

        for message in manage_positions(
            state,
            current_prices,
            market
        ):
            telegram(message)

        for message in open_positions(
            state,
            market,
            current_prices
        ):
            telegram(message)

        text_report = report(
            state,
            symbols,
            market,
            current_prices
        )

        print(text_report)

        if added_shadows:
            print(
                "Yeni golge adaylari:",
                ", ".join(
                    x["symbol"]
                    for x in added_shadows
                )
            )

        if REPORT_EVERY_SCAN:
            sent = telegram(text_report)

            if sent:
                state["last_report"] = iso_now()

        save_state(state)

        print("TARAMA TAMAMLANDI.")

    except Exception as exc:
        message = (
            f"MASA TARAYICI {VERSION} HATASI\n"
            f"{type(exc).__name__}: {exc}"
        )

        print(message)
        telegram(message)

        if state is not None:
            save_state(state)

        raise


if __name__ == "__main__":
    main()
