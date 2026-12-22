# -*- coding: utf-8 -*-
# ============================================================
# MASA TARAYICI 9.0
# BINANCE SPOT | TL BAZLI SANAL ISLEM
# GOLGE SINYAL TAKIBI
# KAPANMIS MUM ANALIZI
# RISK BAZLI POZISYON BOYUTLANDIRMA
# GUVENLI PORTFOY YUKLEME VE YEDEKLEME
# PORTFOY MUTABAKATI | GUNLUK ZARAR KONTROLU
# FIYAT ANOMALISI KONTROLU
# ESKI STATE DOSYASI UYUMLULUGU
# GERCEK EMIRLER KAPALI
# ============================================================

import os
import json
import time
import math
import shutil
import urllib.request
import urllib.parse
import concurrent.futures

from datetime import datetime, timezone


VERSION = "9.0"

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
MAX_LEDGER_RECORDS = 5000

MIN_SAFE_PRICE_RATIO = 0.05
MAX_SAFE_PRICE_RATIO = 20.0

RECONCILIATION_TOLERANCE = 0.05

REAL_ORDERS_ENABLED = False

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD",
    "USDP", "DAI", "USDE", "USDS", "PYUSD",
    "EURC", "USTC", "BFUSD", "USDD", "FRAX",
    "LUSD", "GUSD", "RLUSD", "USD1", "XUSD",
}

EXCLUDED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

HEADERS = {
    "User-Agent": "Mozilla/5.0 MASA-Scanner/9.0",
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
    except (TypeError, ValueError, OverflowError):
        pass

    return default


def strict_float(value, field_name):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            f"Gecersiz sayisal alan: {field_name}"
        )

    if not math.isfinite(result):
        raise ValueError(
            f"Sonlu olmayan sayisal alan: {field_name}"
        )

    return result


def clamp(value, low, high):
    return max(low, min(high, value))


def log(message):
    print(message, flush=True)


# ------------------------------------------------------------
# HTTP / BINANCE API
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

        for attempt in range(2):
            try:
                raw = request_url(url)

                return json.loads(
                    raw.decode("utf-8")
                )

            except Exception as error:
                last_error = error

                if attempt == 0:
                    time.sleep(1.5)

        log(
            f"API denemesi basarisiz: "
            f"{base} | {last_error}"
        )

    raise RuntimeError(
        f"Binance API erisilemedi: {last_error}"
    )


def get_usdttry_rate():
    """
    USDT/TRY kuru.
    Kur alinmadan TL portfoy hesaplamasi
    veya yeni sanal islem yapilmaz.
    """

    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": "USDTTRY"}
    )

    rate = safe_float(data.get("price"))

    if rate <= 0:
        raise RuntimeError(
            "USDT/TRY kuru gecersiz."
        )

    return rate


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

        if any(
            base.endswith(suffix)
            for suffix in EXCLUDED_SUFFIXES
        ):
            continue

        symbol = item.get("symbol")

        if symbol:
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

    if not isinstance(data, list):
        raise ValueError("Mum verisi liste degil.")

    candles = []
    current_time_ms = int(time.time() * 1000)

    for row in data:
        if len(row) < 7:
            continue

        # Yalnizca kapanmis mumlar kullanilir.
        close_time = int(row[6])

        if close_time >= current_time_ms:
            continue

        candle = {
            "time": int(row[0]),
            "open": safe_float(row[1]),
            "high": safe_float(row[2]),
            "low": safe_float(row[3]),
            "close": safe_float(row[4]),
            "volume": safe_float(row[5]),
        }

        if (
            candle["open"] <= 0
            or candle["high"] <= 0
            or candle["low"] <= 0
            or candle["close"] <= 0
        ):
            continue

        candles.append(candle)

    return candles


def get_current_price(symbol):
    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": symbol}
    )

    price = safe_float(data.get("price"))

    if price <= 0:
        raise ValueError(
            f"{symbol} gecersiz fiyat dondurdu."
        )

    return price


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

    for index in range(1, len(values)):
        change = values[index] - values[index - 1]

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

    for index in range(1, len(candles)):
        current = candles[index]
        previous = candles[index - 1]

        tr = max(
            current["high"] - current["low"],
            abs(
                current["high"]
                - previous["close"]
            ),
            abs(
                current["low"]
                - previous["close"]
            ),
        )

        true_ranges.append(tr)

    values = true_ranges[-period:]

    return sum(values) / len(values)


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return None

    previous = candles[-period - 1:-1]

    average = sum(
        item["volume"]
        for item in previous
    ) / len(previous)

    if average <= 0:
        return None

    return candles[-1]["volume"] / average


# ------------------------------------------------------------
# ZAMAN DILIMI ANALIZI
# ------------------------------------------------------------

def analyze_timeframe(candles):
    if len(candles) < 50:
        return {
            "valid": False,
            "reason": f"Yetersiz kapanmis mum: {len(candles)}/50",
        }

    closes = [
        candle["close"]
        for candle in candles
    ]

    price = closes[-1]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)

    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)
    vol_ratio = volume_ratio(candles)

    if not all(
        value is not None
        for value in (
            ema20,
            ema50,
            rsi,
            atr,
            vol_ratio,
        )
    ):
        return {
            "valid": False,
            "reason": "Teknik gosterge hesaplanamadi",
        }

    if price <= 0 or ema20 <= 0 or ema50 <= 0:
        return {
            "valid": False,
            "reason": "Gecersiz fiyat veya EMA",
        }

    atr_percent = atr / price * 100

    extension = (
        (price - ema20) / ema20 * 100
    )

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
        daily_candles = get_klines(
            symbol, "1d", 100
        )

        four_hour_candles = get_klines(
            symbol, "4h", 100
        )

        weekly_candles = get_klines(
            symbol, "1w", 100
        )

        daily = analyze_timeframe(daily_candles)

        four_hour = analyze_timeframe(
            four_hour_candles
        )

        if not daily["valid"]:
            result["reason"] = (
                "Gunluk: " + daily["reason"]
            )
            return result

        if not four_hour["valid"]:
            result["reason"] = (
                "4 saatlik: " + four_hour["reason"]
            )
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
            result["reason"] = "Gunluk hacim filtresi"
            return result

        if four_hour["volume_ratio"] < MIN_VOLUME_RATIO:
            result["reason"] = "4 saatlik hacim filtresi"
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

        if not (
            RSI_MIN <= four_hour["rsi"] <= RSI_MAX
        ):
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
            total_weight = (
                DAILY_WEIGHT + FOUR_HOUR_WEIGHT
            )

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

        if risk <= 0 or reward <= 0:
            result["reason"] = "Gecersiz risk hesabi"
            return result

        costs = price * (
            FEE_RATE * 2
            + SLIPPAGE_RATE * 2
        )

        net_reward = reward - costs
        net_risk = risk + costs

        reward_risk = (
            net_reward / net_risk
            if net_risk > 0
            else 0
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
                weekly["score"]
                if weekly_available
                else None
            ),
        })

        return result

    except Exception as error:
        result["reason"] = (
            f"{type(error).__name__}: {error}"
        )
        return result


# ------------------------------------------------------------
# STATE
# ------------------------------------------------------------

def default_state():
    return {
        "version": VERSION,
        "currency": "TRY",
        "initial_balance": STARTING_BALANCE,
        "cash": STARTING_BALANCE,
        "positions": {},
        "closed_trades": [],
        "realized_pnl_total": 0.0,
        "shadow": [],
        "daily": {
            "date": now_utc().date().isoformat(),
            "start_equity": STARTING_BALANCE,
            "locked": False,
        },
        "ledger": [],
        "last_scan": None,
        "legacy_migrated": False,
    }


def migrate_legacy_state(state, usdttry):
    """
    8.9 ve daha eski state dosyalarinda miktarlar
    USDT fiyatina gore hesaplanmis olabilir.

    Eski nakit ve maliyet rakamlari kullanicinin
    hedefledigi TL tutarlari olarak korunur.

    Acik pozisyon miktarlari USDT/TRY kuruna gore
    yeniden olceklenir. Boylece eski sanal pozisyonun
    TL karsiligi tutarli hale getirilir.
    """

    if state.get("currency") == "TRY":
        return state

    if usdttry <= 0:
        raise ValueError(
            "Eski portfoy donusumu icin USDT/TRY kuru yok."
        )

    if state.get("legacy_migrated"):
        state["currency"] = "TRY"
        return state

    for symbol, position in state.get(
        "positions", {}
    ).items():

        if not isinstance(position, dict):
            raise ValueError(
                f"{symbol} eski pozisyon kaydi bozuk."
            )

        quantity = strict_float(
            position.get("quantity"),
            f"{symbol}.quantity"
        )

        if quantity <= 0:
            raise ValueError(
                f"{symbol} eski miktari gecersiz."
            )

        position["quantity"] = quantity / usdttry

    for trade in state.get("closed_trades", []):
        if not isinstance(trade, dict):
            continue

        quantity = safe_float(
            trade.get("quantity")
        )

        if quantity > 0:
            trade["quantity"] = quantity / usdttry

    state["currency"] = "TRY"
    state["legacy_migrated"] = True

    log(
        "Eski portfoy TL muhasebesine uyarlandi. "
        "Eski nakit ve TL maliyet kayitlari korundu."
    )

    return state


def normalize_state(state):
    if not isinstance(state, dict):
        raise ValueError(
            "State dosyasi sozluk formatinda degil."
        )

    state.setdefault("version", VERSION)
    state.setdefault(
        "initial_balance",
        STARTING_BALANCE
    )

    if "cash" not in state:
        has_history = bool(
            state.get("positions")
            or state.get("closed_trades")
            or state.get("ledger")
        )

        if has_history:
            raise ValueError(
                "Nakit alani eksik ancak portfoy gecmisi var."
            )

        state["cash"] = STARTING_BALANCE

    state.setdefault("positions", {})
    state.setdefault("closed_trades", [])
    state.setdefault("shadow", [])
    state.setdefault("ledger", [])
    state.setdefault("last_scan", None)
    state.setdefault("realized_pnl_total", None)

    if not isinstance(state["positions"], dict):
        raise ValueError("Pozisyon kayitlari bozuk.")

    if not isinstance(state["closed_trades"], list):
        raise ValueError("Kapanan islem kayitlari bozuk.")

    if not isinstance(state["shadow"], list):
        raise ValueError("Golge sinyal kayitlari bozuk.")

    if not isinstance(state["ledger"], list):
        raise ValueError("Muhasebe kayitlari bozuk.")

    state["cash"] = strict_float(
        state["cash"], "cash"
    )

    state["initial_balance"] = strict_float(
        state["initial_balance"],
        "initial_balance"
    )

    if state["cash"] < 0:
        raise ValueError("Nakit bakiyesi negatif.")

    if state["initial_balance"] <= 0:
        raise ValueError("Baslangic bakiyesi gecersiz.")

    if state["realized_pnl_total"] is None:
        state["realized_pnl_total"] = sum(
            safe_float(item.get("net_pnl"))
            for item in state["closed_trades"]
            if isinstance(item, dict)
        )

    state["realized_pnl_total"] = strict_float(
        state["realized_pnl_total"],
        "realized_pnl_total"
    )

    for symbol, position in state["positions"].items():
        if not isinstance(position, dict):
            raise ValueError(
                f"{symbol} pozisyon kaydi bozuk."
            )

        for field in (
            "quantity",
            "cost",
            "entry_price",
        ):
            if field not in position:
                raise ValueError(
                    f"{symbol} pozisyonunda {field} eksik."
                )

            position[field] = strict_float(
                position[field],
                f"{symbol}.{field}"
            )

        if position["quantity"] <= 0:
            raise ValueError(
                f"{symbol} pozisyon miktari gecersiz."
            )

        if position["cost"] <= 0:
            raise ValueError(
                f"{symbol} pozisyon maliyeti gecersiz."
            )

        if position["entry_price"] <= 0:
            raise ValueError(
                f"{symbol} giris fiyati gecersiz."
            )

        position.setdefault(
            "stop",
            position["entry_price"] * 0.97
        )

        position.setdefault(
            "target",
            position["entry_price"] * 1.04
        )

        position.setdefault("opened", None)
        position.setdefault("entry_score", 0)

        position.setdefault(
            "highest_price",
            position["entry_price"]
        )

        for field in (
            "stop",
            "target",
            "highest_price",
        ):
            position[field] = strict_float(
                position[field],
                f"{symbol}.{field}"
            )

    if "daily" not in state:
        state["daily"] = {}

    if not isinstance(state["daily"], dict):
        raise ValueError("Gunluk kontrol alani bozuk.")

    daily = state["daily"]

    daily.setdefault(
        "date",
        now_utc().date().isoformat()
    )

    invested = sum(
        safe_float(position.get("cost"))
        for position in state["positions"].values()
    )

    daily.setdefault(
        "start_equity",
        state["cash"] + invested
    )

    daily.setdefault("locked", False)

    if not isinstance(daily["locked"], bool):
        raise ValueError(
            "Gunluk zarar kilidi boolean degil."
        )

    daily["start_equity"] = strict_float(
        daily["start_equity"],
        "daily.start_equity"
    )

    if daily["start_equity"] <= 0:
        raise ValueError(
            "Gunluk baslangic portfoy degeri gecersiz."
        )

    if not isinstance(daily["date"], str):
        raise ValueError("Gunluk tarih alani bozuk.")

    for item in state["shadow"]:
        if not isinstance(item, dict):
            raise ValueError("Golge sinyal kaydi bozuk.")

        item.setdefault("measurements", {})

        if not isinstance(item["measurements"], dict):
            raise ValueError(
                "Golge sinyal olcumleri bozuk."
            )

    state.setdefault("currency", "TRY")

    return state


# ------------------------------------------------------------
# BOZUK STATE YEDEKLEME
# ------------------------------------------------------------

def backup_broken_state():
    if not os.path.exists(STATE_FILE):
        return None

    stamp = now_utc().strftime(
        "%Y%m%dT%H%M%SZ"
    )

    backup_file = (
        f"{STATE_FILE}.corrupt.{stamp}"
    )

    counter = 1

    while os.path.exists(backup_file):
        backup_file = (
            f"{STATE_FILE}.corrupt."
            f"{stamp}.{counter}"
        )
        counter += 1

    shutil.copy2(
        STATE_FILE,
        backup_file
    )

    return backup_file


def load_state(usdttry):
    if not os.path.exists(STATE_FILE):
        log(
            "State dosyasi bulunamadi. "
            "100 TL ilk bakiye olusturuluyor."
        )

        return default_state()

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:
            state = json.load(file)

        if not isinstance(state, dict):
            raise ValueError(
                "State JSON sozluk formatinda degil."
            )

        state = migrate_legacy_state(
            state,
            usdttry
        )

        state = normalize_state(state)

        log(
            f"State yuklendi. "
            f"Surum: {state.get('version', 'bilinmiyor')}"
        )

        return state

    except Exception as error:
        log(f"State yuklenemedi: {error}")

        backup_path = None
        backup_error = None

        try:
            backup_path = backup_broken_state()
        except Exception as backup_exception:
            backup_error = backup_exception

        if backup_path:
            message = (
                f"Portfoy dosyasi okunamadi: {error}. "
                f"Orijinal dosya korundu. "
                f"Yedek: {backup_path}. "
                "Yeni bakiye olusturulmadi."
            )

        elif backup_error:
            message = (
                f"Portfoy dosyasi okunamadi: {error}. "
                f"Yedekleme basarisiz: {backup_error}. "
                "Yeni bakiye olusturulmadi."
            )

        else:
            message = (
                f"Portfoy dosyasi okunamadi: {error}. "
                "Yeni bakiye olusturulmadi."
            )

        raise RuntimeError(message)


def save_state(state):
    state = normalize_state(state)

    state["version"] = VERSION
    state["currency"] = "TRY"
    state["last_scan"] = timestamp()

    temporary = STATE_FILE + ".tmp"

    try:
        with open(
            temporary,
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(
                state,
                file,
                ensure_ascii=False,
                indent=2,
                allow_nan=False
            )

            file.flush()
            os.fsync(file.fileno())

        os.replace(
            temporary,
            STATE_FILE
        )

    except Exception:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass

        raise


# ------------------------------------------------------------
# FIYAT ANOMALISI
# ------------------------------------------------------------

def check_position_price(position, current_price):
    entry = safe_float(
        position.get("entry_price")
    )

    if entry <= 0 or current_price <= 0:
        return {
            "safe": False,
            "reason": "Gecersiz giris veya guncel fiyat",
            "ratio": 0,
        }

    ratio = current_price / entry

    if ratio < MIN_SAFE_PRICE_RATIO:
        return {
            "safe": False,
            "reason": (
                "Guncel fiyat giris fiyatinin "
                "%5'inden dusuk"
            ),
            "ratio": ratio,
        }

    if ratio > MAX_SAFE_PRICE_RATIO:
        return {
            "safe": False,
            "reason": (
                "Guncel fiyat giris fiyatinin "
                "20 katindan yuksek"
            ),
            "ratio": ratio,
        }

    return {
        "safe": True,
        "reason": "",
        "ratio": ratio,
    }


# ------------------------------------------------------------
# PORTFOY HESABI - TL
# ------------------------------------------------------------

def position_market_value(position, current_price, usdttry):
    return (
        safe_float(position.get("quantity"))
        * current_price
        * usdttry
    )


def position_cost(position):
    return safe_float(
        position.get("cost")
    )


def portfolio_snapshot(state, usdttry):
    state = normalize_state(state)

    if usdttry <= 0:
        raise ValueError("USDT/TRY kuru gecersiz.")

    cash = safe_float(state.get("cash"))

    market_value = 0.0
    cost_basis = 0.0
    unrealized = 0.0

    details = []
    anomalies = []

    for symbol, position in state["positions"].items():
        price = get_current_price(symbol)

        quantity = safe_float(
            position.get("quantity")
        )

        cost = position_cost(position)

        value = position_market_value(
            position,
            price,
            usdttry
        )

        anomaly = check_position_price(
            position,
            price
        )

        market_value += value
        cost_basis += cost
        unrealized += value - cost

        detail = {
            "symbol": symbol,
            "price": price,
            "quantity": quantity,
            "cost": cost,
            "value": value,
            "unrealized": value - cost,
            "entry_price": safe_float(
                position.get("entry_price")
            ),
            "price_safe": anomaly["safe"],
            "price_warning": anomaly["reason"],
            "price_ratio": anomaly["ratio"],
        }

        details.append(detail)

        if not anomaly["safe"]:
            anomalies.append(detail)

    equity = cash + market_value

    return {
        "cash": cash,
        "market_value": market_value,
        "cost_basis": cost_basis,
        "unrealized": unrealized,
        "equity": equity,
        "details": details,
        "anomalies": anomalies,
    }


def closed_net_result(state):
    return safe_float(
        state.get("realized_pnl_total")
    )


def expected_equity(state, snapshot):
    initial = safe_float(
        state["initial_balance"]
    )

    realized = closed_net_result(state)

    return (
        initial
        + realized
        + snapshot["unrealized"]
    )


def reconcile_portfolio(state, snapshot):
    expected = expected_equity(
        state,
        snapshot
    )

    actual = snapshot["equity"]

    difference = actual - expected

    return {
        "expected": expected,
        "actual": actual,
        "difference": difference,
        "ok": (
            abs(difference)
            <= RECONCILIATION_TOLERANCE
        ),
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
# SANAL ISLEM - TL
# ------------------------------------------------------------

def open_position(
    state,
    signal,
    usdttry,
    equity
):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gercek emir sistemi devre disidir."
        )

    state = normalize_state(state)

    symbol = signal["symbol"]

    if symbol in state["positions"]:
        return False

    if len(state["positions"]) >= MAX_OPEN_POSITIONS:
        return False

    if usdttry <= 0:
        return False

    price = safe_float(signal.get("price"))
    stop = safe_float(signal.get("stop"))

    if price <= 0 or stop <= 0 or stop >= price:
        return False

    cash = safe_float(state["cash"])

    if cash <= 0:
        return False

    # Stop mesafesine gore risk bazli pozisyon boyutu.
    stop_distance_percent = (
        (price - stop) / price
    )

    if stop_distance_percent <= 0:
        return False

    risk_budget_tl = equity * RISK_PER_TRADE

    risk_based_amount_tl = (
        risk_budget_tl
        / stop_distance_percent
    )

    amount_tl = min(
        MAX_TRADE_AMOUNT,
        cash,
        risk_based_amount_tl
    )

    if amount_tl <= 0:
        return False

    # TL tutari USDT'ye cevrilir.
    amount_usdt = amount_tl / usdttry

    execution_price = (
        price * (1 + SLIPPAGE_RATE)
    )

    quantity = (
        amount_usdt / execution_price
    ) * (1 - FEE_RATE)

    if quantity <= 0:
        return False

    state["cash"] -= amount_tl

    state["positions"][symbol] = {
        "symbol": symbol,
        "entry_price": execution_price,
        "quantity": quantity,
        "cost": amount_tl,
        "stop": stop,
        "target": signal["target"],
        "opened": timestamp(),
        "entry_score": signal["score"],
        "highest_price": execution_price,
        "currency": "TRY",
    }

    state["ledger"].append({
        "type": "OPEN",
        "symbol": symbol,
        "amount": amount_tl,
        "currency": "TRY",
        "time": timestamp(),
    })

    state["ledger"] = (
        state["ledger"][-MAX_LEDGER_RECORDS:]
    )

    return True


def close_position(
    state,
    symbol,
    price,
    reason,
    usdttry
):
    state = normalize_state(state)

    position = state["positions"].get(symbol)

    if not position:
        return False

    if usdttry <= 0 or price <= 0:
        return False

    quantity = safe_float(
        position.get("quantity")
    )

    if quantity <= 0:
        log(
            f"{symbol}: Pozisyon miktari gecersiz."
        )
        return False

    execution_price = (
        price * (1 - SLIPPAGE_RATE)
    )

    # USDT bazli satis tutari TL'ye cevrilir.
    gross_tl = (
        quantity
        * execution_price
        * usdttry
    )

    fee_tl = gross_tl * FEE_RATE
    proceeds_tl = gross_tl - fee_tl

    cost_tl = safe_float(
        position.get("cost")
    )

    net_pnl_tl = proceeds_tl - cost_tl

    state["cash"] += proceeds_tl

    record = {
        "symbol": symbol,
        "entry_price": safe_float(
            position.get("entry_price")
        ),
        "exit_price": execution_price,
        "quantity": quantity,
        "cost": cost_tl,
        "proceeds": proceeds_tl,
        "net_pnl": net_pnl_tl,
        "reason": reason,
        "opened": position.get("opened"),
        "closed": timestamp(),
        "currency": "TRY",
        "usdttry_at_close": usdttry,
    }

    state["closed_trades"].append(record)

    state["realized_pnl_total"] = (
        safe_float(state.get("realized_pnl_total"))
        + net_pnl_tl
    )

    state["ledger"].append({
        "type": "CLOSE",
        "symbol": symbol,
        "amount": proceeds_tl,
        "pnl": net_pnl_tl,
        "currency": "TRY",
        "time": timestamp(),
    })

    state["closed_trades"] = (
        state["closed_trades"][-MAX_CLOSED_TRADES:]
    )

    state["ledger"] = (
        state["ledger"][-MAX_LEDGER_RECORDS:]
    )

    del state["positions"][symbol]

    return True


def manage_positions(state, usdttry):
    state = normalize_state(state)

    for symbol in list(state["positions"].keys()):
        position = state["positions"][symbol]

        try:
            price = get_current_price(symbol)

            anomaly = check_position_price(
                position,
                price
            )

            if not anomaly["safe"]:
                log(
                    f"FIYAT ANOMALISI: {symbol} | "
                    f"Giris: {position['entry_price']:.8f} | "
                    f"Son: {price:.8f} | "
                    f"Oran: {anomaly['ratio']:.6f} | "
                    "Otomatik kapatma yapilmadi."
                )
                continue

            position["highest_price"] = max(
                safe_float(
                    position.get("highest_price")
                ),
                price
            )

            entry = safe_float(
                position.get("entry_price")
            )

            stop = safe_float(
                position.get("stop")
            )

            target = safe_float(
                position.get("target")
            )

            change = (
                (price - entry) / entry * 100
                if entry > 0
                else 0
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
                    "STOP",
                    usdttry
                )

            elif price >= target:
                close_position(
                    state,
                    symbol,
                    price,
                    "HEDEF",
                    usdttry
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

    current_time = time.time()

    for item in state["shadow"]:
        entry = safe_float(
            item.get("entry_price")
        )

        if entry <= 0:
            continue

        if not isinstance(item.get("measurements"), dict):
            item["measurements"] = {}

        created_epoch = safe_float(
            item.get("created_epoch")
        )

        # Eski kayitlarda epoch yoksa olcum baslatilmaz.
        if created_epoch <= 0:
            continue

        elapsed = current_time - created_epoch

        for horizon, hours in SHADOW_HORIZONS.items():
            if horizon in item["measurements"]:
                continue

            if elapsed < hours * 3600:
                continue

            try:
                price = get_current_price(
                    item["symbol"]
                )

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
                    f"{item.get('symbol')} "
                    f"{horizon}: {error}"
                )


def shadow_statistics(state):
    state = normalize_state(state)

    result = {}

    for horizon in SHADOW_HORIZONS:
        values = []

        for item in state["shadow"]:
            measurements = item.get(
                "measurements", {}
            )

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
            1 for value in values
            if value > 0
        )

        pending = sum(
            1
            for item in state["shadow"]
            if horizon not in item.get(
                "measurements", {}
            )
        )

        result[horizon] = {
            "count": len(values),
            "pending": pending,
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
        if gross_loss > 0
        else 0
    )

    net = closed_net_result(state)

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
        "average": (
            sum(
                safe_float(item.get("net_pnl"))
                for item in trades
            ) / total
            if total else 0
        ),
    }


# ------------------------------------------------------------
# RED NEDENLERI
# ------------------------------------------------------------

def count_rejections(results):
    counts = {}

    for result in results:
        if result["approved"]:
            continue

        reason = result.get(
            "reason",
            "Bilinmiyor"
        )

        counts[reason] = (
            counts.get(reason, 0) + 1
        )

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
    shadow_stats,
    trade_management_allowed,
    usdttry,
):
    state = normalize_state(state)

    performance = performance_statistics(state)

    approved = [
        item
        for item in results
        if item["approved"]
    ]

    lines = [
        f"MASA TARAYICI {VERSION}",
        (
            f"Saat: "
            f"{now_utc().strftime('%Y-%m-%d %H:%M UTC')}"
        ),
        "Piyasa: Binance Spot USDT pariteleri",
        f"USDT/TRY kuru: {usdttry:.4f}",
        "Portfoy para birimi: TL",
        "Puanlar kazanma olasiligi degildir.",
        "Gercek emir gonderimi kapali.",
        "Yalnizca kapanmis mumlar analiz edilir.",
        "Haftalik veri yetersizse haftalik agirlik cikarilir.",
        "Gunluk ve 4 saatlik agirliklar yeniden olceklenir.",
        "-" * 40,
        f"Taranan: {len(results) + len(errors)}",
        f"Analiz edilen: {len(results)}",
        f"Analiz hatasi: {len(errors)}",
        f"Birlesik AL adayi: {len(approved)}",
        f"Acik sanal pozisyon: {len(state['positions'])}",
        "-" * 40,
        "SANAL PORTFOY - TL",
        f"Baslangic: {state['initial_balance']:.2f} TL",
        f"Nakit: {snapshot['cash']:.2f} TL",
        (
            f"Acik pozisyon piyasa degeri: "
            f"{snapshot['market_value']:.2f} TL"
        ),
        f"Toplam deger: {snapshot['equity']:.2f} TL",
        (
            f"Toplam sonuc: "
            f"{snapshot['equity'] - state['initial_balance']:+.2f} TL"
        ),
        f"Gunluk degisim: %{daily_change:+.2f}",
        (
            "Gunluk zarar kilidi: "
            + (
                "AKTIF"
                if state["daily"].get("locked", False)
                else "PASIF"
            )
        ),
        (
            "Pozisyon yonetimi: "
            + (
                "ACIK"
                if trade_management_allowed
                else "DURDURULDU - MUTABAKAT HATASI"
            )
        ),
        "-" * 40,
        "PORTFOY MUTABAKATI",
        (
            f"Kapanan islemler net sonucu: "
            f"{closed_net_result(state):+.2f} TL"
        ),
        (
            f"Acik pozisyon gerceklesmemis sonucu: "
            f"{snapshot['unrealized']:+.2f} TL"
        ),
        (
            f"Beklenen portfoy degeri: "
            f"{reconciliation['expected']:.2f} TL"
        ),
        (
            f"Gercek portfoy degeri: "
            f"{reconciliation['actual']:.2f} TL"
        ),
        (
            f"Aciklanamayan fark: "
            f"{reconciliation['difference']:+.4f} TL"
        ),
        (
            "Mutabakat: "
            + (
                "BASARILI"
                if reconciliation["ok"]
                else "HATALI - YENI ISLEM YASAK"
            )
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
        (
            f"Islem basina sonuc: "
            f"{performance['average']:+.4f} TL"
        ),
        (
            f"Toplam gerceklesmis sonuc: "
            f"{performance['net']:+.2f} TL"
        ),
        "-" * 40,
        "ACIK POZISYONLAR",
    ]

    if not snapshot["details"]:
        lines.append("Acik pozisyon yok.")

    for item in snapshot["details"]:
        entry = item["entry_price"]

        change = (
            (item["price"] - entry) / entry * 100
            if entry > 0 else 0
        )

        warning = ""

        if not item["price_safe"]:
            warning = (
                " | FIYAT ANOMALISI - OTOMATIK KAPATMA YOK"
            )

        lines.append(
            f"{item['symbol']}: "
            f"giris {entry:.8f} USDT | "
            f"son {item['price']:.8f} USDT | "
            f"degisim %{change:+.2f} | "
            f"deger {item['value']:.2f} TL"
            f"{warning}"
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
        lines.append(
            f"{reason}: {count}"
        )

    if errors:
        lines.extend([
            "-" * 40,
            "ANALIZ HATALARI",
        ])

        for item in errors[:15]:
            lines.append(
                f"{item['symbol']}: {item['reason']}"
            )

    if snapshot["anomalies"]:
        lines.extend([
            "-" * 40,
            "FIYAT ANOMALISI UYARILARI",
        ])

        for item in snapshot["anomalies"]:
            lines.append(
                f"{item['symbol']}: "
                f"{item['price_warning']}"
            )

    lines.extend([
        "-" * 40,
        "GERCEK EMIR: KAPALI",
        "Baslangic sanal sermayesi: 100 TL",
        "Islem limiti: 20 TL",
        "Risk bazli pozisyon boyutlandirma aktif.",
        "Komisyon ve kayma TL hesabina dahildir.",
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
        return False

    url = (
        f"https://api.telegram.org/"
        f"bot{token}/sendMessage"
    )

    chunks = []

    while len(message) > 3900:
        split_at = message.rfind(
            "\n", 0, 3900
        )

        if split_at < 1000:
            split_at = 3900

        chunks.append(message[:split_at])
        message = message[split_at:].lstrip()

    if message:
        chunks.append(message)

    success = True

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
            success = False
            log(
                f"Telegram gonderim hatasi: {error}"
            )

    return success


# ------------------------------------------------------------
# ANA TARAMA
# ------------------------------------------------------------

def run_scan():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError(
            "Gercek emirler bu surumde desteklenmez."
        )

    log(
        f"MASA TARAYICI {VERSION} baslatildi."
    )

    # Kur olmadan TL muhasebesi yapilmaz.
    usdttry = get_usdttry_rate()

    log(
        f"Guncel USDT/TRY: {usdttry:.4f}"
    )

    state = load_state(usdttry)

    # Ilk portfoy degerlemesi.
    initial_snapshot = portfolio_snapshot(
        state,
        usdttry
    )

    initial_reconciliation = reconcile_portfolio(
        state,
        initial_snapshot
    )

    trade_management_allowed = (
        initial_reconciliation["ok"]
        and not initial_snapshot["anomalies"]
    )

    if not initial_reconciliation["ok"]:
        log(
            "PORTFOY MUTABAKATI BASARISIZ. "
            "Pozisyon yonetimi durduruldu."
        )

    elif initial_snapshot["anomalies"]:
        log(
            "FIYAT ANOMALISI VAR. "
            "Yeni islem acilmasi engellenecek."
        )

    else:
        log(
            "Ilk portfoy mutabakati basarili."
        )

        manage_positions(
            state,
            usdttry
        )

    # Pozisyon yonetiminden sonra tekrar hesapla.
    snapshot = portfolio_snapshot(
        state,
        usdttry
    )

    reconciliation = reconcile_portfolio(
        state,
        snapshot
    )

    daily_change = update_daily_state(
        state,
        snapshot["equity"]
    )

    # Golge takip sanal portfoyden bagimsizdir.
    update_shadow(state)

    shadow_stats = shadow_statistics(state)

    log("Binance Spot sembolleri aliniyor...")

    symbols = get_exchange_symbols()

    log(
        f"Taranacak sembol: {len(symbols)}"
    )

    results = []
    errors = []

    def worker(symbol):
        return analyze_symbol(symbol)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=6
    ) as executor:

        futures = {
            executor.submit(worker, symbol): symbol
            for symbol in symbols
        }

        for future in concurrent.futures.as_completed(
            futures
        ):
            symbol = futures[future]

            try:
                result = future.result()

                if result.get("reason", "").startswith((
                    "ValueError:",
                    "RuntimeError:",
                    "HTTPError:",
                    "URLError:",
                )):
                    errors.append({
                        "symbol": symbol,
                        "reason": result["reason"],
                    })
                else:
                    results.append(result)

            except Exception as error:
                errors.append({
                    "symbol": symbol,
                    "reason": (
                        f"{type(error).__name__}: {error}"
                    ),
                })

    approved = sorted(
        [
            item
            for item in results
            if item["approved"]
        ],
        key=lambda item: item["score"],
        reverse=True
    )

    # Mutabakat ve fiyat kontrolleri tekrar yapilir.
    can_open = (
        reconciliation["ok"]
        and trade_management_allowed
        and not snapshot["anomalies"]
        and not state["daily"].get("locked", False)
    )

    if not reconciliation["ok"]:
        log(
            "PORTFOY MUTABAKATI HATALI. "
            "YENI SANAL POZISYON ACILMAYACAK."
        )

    if snapshot["anomalies"]:
        log(
            "FIYAT ANOMALISI NEDENIYLE "
            "YENI POZISYON ACILMAYACAK."
        )

    if state["daily"].get("locked", False):
        log(
            "GUNLUK ZARAR KILIDI AKTIF. "
            "Yeni pozisyon acilmayacak."
        )

    opened = 0

    if can_open:
        for signal in approved:
            if (
                len(state["positions"])
                >= MAX_OPEN_POSITIONS
            ):
                break

            # Her yeni pozisyon oncesinde nakit ve
            # portfoy degeri yeniden kontrol edilir.
            current_equity = (
                state["cash"]
                + sum(
                    safe_float(position["quantity"])
                    * get_current_price(symbol)
                    * usdttry
                    for symbol, position
                    in state["positions"].items()
                )
            )

            if open_position(
                state,
                signal,
                usdttry,
                current_equity
            ):
                opened += 1
                add_shadow_signal(state, signal)

    log(
        f"Yeni acilan sanal pozisyon: {opened}"
    )

    # Son portfoy hesaplamasi.
    snapshot = portfolio_snapshot(
        state,
        usdttry
    )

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
        shadow_stats,
        trade_management_allowed,
        usdttry,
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
            "Portfoy para birimi: TL\n"
            "Gercek emir gonderimi kapali.\n"
            "Mevcut portfoy dosyasi otomatik sifirlanmadi."
        )

        log(message)
        telegram_send(message)

        raise
