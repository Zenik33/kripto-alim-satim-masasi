
# -*- coding: utf-8 -*-
# ============================================================
# MASA TARAYICI 9.12
# BINANCE SPOT | TL BAZLI SANAL ISLEM
# GUVENLI PORTFOY MUHASEBESI
# STATE YEDEKLEME VE ATOMIK KAYIT
# KAPANMIS MUM ANALIZI
# RISK BAZLI POZISYON BOYUTLANDIRMA
# GOLGE SINYAL TAKIBI
# FIYAT ANOMALISI KONTROLU
# GUNLUK ZARAR KONTROLU
# OTOMATIK MIKTAR DEGISIKLIGI YOK
# GERCEK EMIRLER KAPALI
# ============================================================

import os
import json
import time
import math
import shutil
import urllib.request
import urllib.error
import urllib.parse
import email.utils
import concurrent.futures

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from telegram_archive import archive_sent_message_safely, telegram_message_metadata

def save_report_archive(report):
    """Telegram'a gonderilen raporun aynisini GitHub arsivine kaydeder."""
    os.makedirs("reports/crypto", exist_ok=True)
    now = datetime.now(timezone.utc)
    filename = now.strftime("%Y-%m-%d_%H-%M-%S") + ".txt"
    path = os.path.join("reports/crypto", filename)
    with open(path, "w", encoding="utf-8") as file:
        file.write(report.rstrip() + "\n")
    with open("reports/crypto/latest.txt", "w", encoding="utf-8") as file:
        file.write(report.rstrip() + "\n")
    log(f"Kripto raporu arsivlendi: {path}")



VERSION = "9.12"
STRATEGY_VERSION = "v7.3"
ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")

BASE_URL = "https://data-api.binance.vision"
BACKUP_URL = "https://api.binance.com"
STATE_FILE = "paper_state.json"

STARTING_BALANCE = 100.0
MAX_TRADE_AMOUNT = 20.0
MAX_OPEN_POSITIONS = 5
MAX_SYMBOLS_TO_ANALYZE = 150
PAPER_EXIT_INTERVAL = "15m"
PAPER_EXIT_INTERVAL_MS = 15 * 60 * 1000
PAPER_EXIT_CANDLE_LIMIT = 1000
PAPER_EXIT_MAX_PAGES = 4
PAPER_TRAILING_ACTIVATION_PERCENT = 3.0
PAPER_TRAILING_DISTANCE_PERCENT = 0.02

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

# Gölge izleme eşiği işlem filtresi değildir; yalnızca ölçüm adayı seçer.
SHADOW_MIN_COMBINED_SCORE = 55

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
SHADOW_MEASUREMENT_DELAY_HOURS = 1.0
MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN = 100
MAX_CLOSED_TRADES = 1000
MAX_LEDGER_RECORDS = 5000

MIN_SAFE_PRICE_RATIO = 0.05
MAX_SAFE_PRICE_RATIO = 20.0

RECONCILIATION_TOLERANCE = 0.05

REAL_ORDERS_ENABLED = False

EXCLUDED_BASES = {
    "USDC", "USDT", "BUSD", "TUSD", "FDUSD",
    "USDP", "DAI", "USDE", "USDS", "PYUSD", "U",
    "EURC", "USTC", "BFUSD", "USDD", "FRAX",
    "LUSD", "GUSD", "RLUSD", "USD1", "XUSD", "RWUSD",
}

# Binance bStocks are tokenized securities, not crypto assets. Binance
# names these instruments with a trailing B; only known crypto base assets
# that naturally end in B are allowed through this conservative filter.
CRYPTO_BASES_ENDING_B = {
    "BNB", "DGB", "TRB", "CKB", "SHIB", "ARB", "BB", "YB",
}

EXCLUDED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")

HEADERS = {
    "User-Agent": "Mozilla/5.0 MASA-Scanner/9.12",
    "Accept": "application/json",
}


# ============================================================
# GENEL YARDIMCILAR
# ============================================================

def now_utc():
    return datetime.now(timezone.utc)


def local_date():
    """Gunluk risk donemini Turkiye takvim gunune gore belirler."""
    return datetime.now(ISTANBUL_TZ).date().isoformat()


def timestamp():
    return now_utc().isoformat()


def initial_last_managed_candle_time(opened_at):
    """Skip the partial 15m candle in which a paper position was opened."""
    if not isinstance(opened_at, str) or not opened_at.strip():
        return None
    try:
        opened_dt = datetime.fromisoformat(
            opened_at.strip().replace("Z", "+00:00")
        )
        if opened_dt.tzinfo is None:
            opened_dt = opened_dt.replace(tzinfo=timezone.utc)
        opened_ms = int(opened_dt.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError, OSError):
        return None

    bucket = (opened_ms // PAPER_EXIT_INTERVAL_MS) * PAPER_EXIT_INTERVAL_MS
    if opened_ms % PAPER_EXIT_INTERVAL_MS == 0:
        return max(0, bucket - PAPER_EXIT_INTERVAL_MS)
    return bucket


def safe_float(value, default=0.0):
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def strict_float(value, field):
    if isinstance(value, bool):
        raise ValueError(f"Gecersiz sayisal alan: {field}")

    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"Gecersiz sayisal alan: {field}")

    if not math.isfinite(result):
        raise ValueError(f"Sonlu olmayan sayisal alan: {field}")

    return result


def clamp(value, low, high):
    return max(low, min(high, value))


def log(message):
    print(message, flush=True)


# ============================================================
# HTTP / BINANCE
# ============================================================

def request_url(url, timeout=25):
    request = urllib.request.Request(url, headers=HEADERS)

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _binance_retry_after_seconds(error, fallback):
    """429 yanitindaki Retry-After degerini saniye olarak cozer."""
    headers = getattr(error, "headers", None)
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is not None:
        try:
            delay = float(raw)
            if math.isfinite(delay) and delay >= 0:
                return delay
        except (TypeError, ValueError, OverflowError):
            try:
                retry_at = email.utils.parsedate_to_datetime(str(raw))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - now_utc()).total_seconds()
                if math.isfinite(delay):
                    return max(0.0, delay)
            except (TypeError, ValueError, OverflowError):
                pass
    return fallback


def api_get(path, params=None):
    query = urllib.parse.urlencode(params or {})
    last_error = None

    for base in (BASE_URL, BACKUP_URL):
        url = base + path

        if query:
            url += "?" + query

        for attempt in range(3):
            try:
                raw = request_url(url)
                return json.loads(raw.decode("utf-8"))

            except urllib.error.HTTPError as error:
                last_error = error
                # HTTP 451 is an explicit regional/legal restriction. Do not
                # retry it or switch hosts in an attempt to route around it.
                if error.code == 451:
                    raise RuntimeError(
                        "Binance HTTP 451: bolgesel erisim kisitlamasi; "
                        "alternatif API adresine gecilmedi."
                    ) from error

                # 418 means Binance has temporarily banned this IP. 429 is
                # an IP-wide rate limit: honor Retry-After and never switch
                # API hosts to evade the same limit.
                if error.code == 418:
                    raise RuntimeError(
                        "Binance HTTP 418: IP gecici olarak engellendi; "
                        "istekler durduruldu."
                    ) from error
                if error.code == 429:
                    if attempt >= 2:
                        raise RuntimeError(
                            "Binance HTTP 429: hiz siniri uc denemede "
                            "aşilamadi; tarama durduruldu."
                        ) from error
                    delay = _binance_retry_after_seconds(
                        error, fallback=2 ** (attempt + 1)
                    )
                    if delay > 60:
                        raise RuntimeError(
                            f"Binance HTTP 429: Retry-After {delay:.1f} sn; "
                            "tarama erken tekrar denememek icin durduruldu."
                        ) from error
                    time.sleep(delay)
                    continue

                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))

            except Exception as error:
                last_error = error

                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))

        log(f"API hatasi: {base} | {last_error}")

    raise RuntimeError(f"Binance API erisilemedi: {last_error}")


def get_usdttry_rate():
    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": "USDTTRY"}
    )

    if not isinstance(data, dict):
        raise ValueError("USDT/TRY API cevabi nesne degil.")

    rate = strict_float(data.get("price"), "USDTTRY.price")

    if rate <= 0:
        raise RuntimeError("USDT/TRY kuru gecersiz.")

    return rate


def get_exchange_symbols():
    """Spot USDT evrenini 24 saatlik gercek kotasyon hacmine gore siralar."""
    data = api_get("/api/v3/exchangeInfo")
    if not isinstance(data, dict) or not isinstance(data.get("symbols"), list):
        raise ValueError("Borsa sembol bilgisi gecersiz.")

    eligible = set()

    for item in data["symbols"]:
        if not isinstance(item, dict):
            continue
        if item.get("status") != "TRADING":
            continue

        if item.get("quoteAsset") != "USDT":
            continue

        if item.get("isSpotTradingAllowed") is False:
            continue

        base = item.get("baseAsset")
        symbol = item.get("symbol")

        # API yanitindaki tip/kimlik bozukluklari tum taramayi dusurmesin.
        if not isinstance(base, str) or not isinstance(symbol, str):
            continue

        base = base.strip().upper()
        symbol = symbol.strip().upper()
        if not base or not symbol or not symbol.endswith("USDT"):
            continue

        if base in EXCLUDED_BASES:
            continue

        if base.endswith("B") and base not in CRYPTO_BASES_ENDING_B:
            continue

        if any(base.endswith(x) for x in EXCLUDED_SUFFIXES):
            continue

        eligible.add(symbol)

    # Dusuk likiditeli ciftler yerine en likit 150 USDT Spot ciftini
    # analiz ederek tarama suresini ve spread kaynakli riski azalt.
    tickers = api_get("/api/v3/ticker/24hr")
    ranked = []

    if not isinstance(tickers, list):
        raise ValueError("24 saatlik ticker cevabi liste degil.")

    for ticker in tickers:
        if not isinstance(ticker, dict):
            continue
        symbol = ticker.get("symbol")
        if not isinstance(symbol, str):
            continue
        symbol = symbol.strip().upper()
        if symbol not in eligible:
            continue
        try:
            quote_volume = strict_float(
                ticker.get("quoteVolume"), "ticker.quoteVolume"
            )
        except ValueError:
            continue
        if quote_volume > 0:
            ranked.append((quote_volume, symbol))

    ranked.sort(reverse=True)
    selected = [symbol for _, symbol in ranked[:MAX_SYMBOLS_TO_ANALYZE]]
    log(
        f"Likidite filtresi: {len(eligible)} uygun ciftten "
        f"en likit {len(selected)} tanesi analiz edilecek."
    )
    return selected


def get_klines(symbol, interval, limit=100, start_time=None):
    params = {
        "symbol": symbol,
        "interval": interval,
        "limit": limit,
    }
    if start_time is not None:
        if (
            isinstance(start_time, bool)
            or not isinstance(start_time, int)
            or start_time < 0
        ):
            raise ValueError("Mum baslangic zamani gecersiz.")
        params["startTime"] = start_time

    data = api_get("/api/v3/klines", params)

    if not isinstance(data, list):
        raise ValueError("Mum verisi liste degil.")

    candles = []
    current_ms = int(time.time() * 1000)
    previous_open_time = None

    for index, row in enumerate(data):
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            raise ValueError(f"Mum kaydi bozuk: satir {index}")

        try:
            raw_open_time = strict_float(row[0], "kline.open_time")
            raw_close_time = strict_float(row[6], "kline.close_time")
            if (
                not raw_open_time.is_integer()
                or not raw_close_time.is_integer()
            ):
                raise ValueError("Mum zaman damgalari tam sayi olmali.")
            open_time = int(raw_open_time)
            close_time = int(raw_close_time)
            candle = {
                "time": open_time,
                "open": strict_float(row[1], "kline.open"),
                "high": strict_float(row[2], "kline.high"),
                "low": strict_float(row[3], "kline.low"),
                "close": strict_float(row[4], "kline.close"),
                "volume": strict_float(row[5], "kline.volume"),
            }
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"Mum sayisal verisi gecersiz: satir {index}") from error

        # Binance mumlari kronolojik ve benzersiz olmali. Sirasi bozuk
        # veya yinelenen veri gostergeleri sessizce carpıtmasin.
        if open_time < 0 or close_time <= open_time:
            raise ValueError(f"Mum zaman araligi gecersiz: satir {index}")
        if previous_open_time is not None and open_time <= previous_open_time:
            raise ValueError("Mum zamanlari sirali ve benzersiz degil.")
        previous_open_time = open_time

        # Acik mum kullanilmaz.
        if close_time >= current_ms:
            continue

        prices = (
            candle["open"],
            candle["high"],
            candle["low"],
            candle["close"],
        )
        if any(value <= 0 for value in prices):
            raise ValueError(f"Mum fiyati pozitif degil: satir {index}")
        if candle["volume"] < 0:
            raise ValueError(f"Mum hacmi negatif: satir {index}")
        if (
            candle["high"] < max(candle["open"], candle["close"], candle["low"])
            or candle["low"] > min(candle["open"], candle["close"])
        ):
            raise ValueError(f"Mum OHLC tutarsiz: satir {index}")

        candles.append(candle)

    return candles


def get_klines_since(symbol, interval, start_time, max_pages=PAPER_EXIT_MAX_PAGES):
    """Fetch all closed candles after a timestamp, with bounded pagination."""
    if interval != PAPER_EXIT_INTERVAL:
        raise ValueError("Pozisyon cikis mum araligi desteklenmiyor.")
    if (
        isinstance(start_time, bool)
        or not isinstance(start_time, int)
        or start_time < 0
    ):
        raise ValueError("Mum baslangic zamani gecersiz.")
    if (
        isinstance(max_pages, bool)
        or not isinstance(max_pages, int)
        or not 1 <= max_pages <= 10
    ):
        raise ValueError("Mum sayfalama siniri gecersiz.")

    candles = []
    cursor = start_time
    for _ in range(max_pages):
        page = get_klines(
            symbol,
            interval,
            limit=PAPER_EXIT_CANDLE_LIMIT,
            start_time=cursor,
        )
        if not page:
            break
        if (
            not isinstance(page[0], dict)
            or isinstance(page[0].get("time"), bool)
            or not isinstance(page[0].get("time"), int)
            or page[0]["time"] < cursor
            or page[0]["time"] % PAPER_EXIT_INTERVAL_MS != 0
        ):
            raise ValueError("Mum verisi istenen baslangictan once.")
        if candles and page[0]["time"] <= candles[-1]["time"]:
            raise ValueError("Sayfali mum verisi kronolojik degil.")
        previous_time = candles[-1]["time"] if candles else None
        for candle in page:
            if (
                not isinstance(candle, dict)
                or isinstance(candle.get("time"), bool)
                or not isinstance(candle.get("time"), int)
                or candle["time"] % PAPER_EXIT_INTERVAL_MS != 0
            ):
                raise ValueError("Mum verisi zamani gecersiz.")
            if previous_time is not None and candle["time"] <= previous_time:
                raise ValueError("Sayfali mum verisi kronolojik degil.")
            previous_time = candle["time"]
        candles.extend(page)
        if len(page) < PAPER_EXIT_CANDLE_LIMIT:
            break
        cursor = page[-1]["time"] + PAPER_EXIT_INTERVAL_MS

    return candles


def get_current_price(symbol):
    data = api_get(
        "/api/v3/ticker/price",
        {"symbol": symbol}
    )

    if not isinstance(data, dict):
        raise ValueError(f"{symbol} fiyat API cevabi nesne degil.")

    price = strict_float(data.get("price"), f"{symbol}.price")

    if price <= 0:
        raise ValueError(f"{symbol} fiyat gecersiz.")

    return price


# ============================================================
# TEKNIK GOSTERGELER
# ============================================================

def ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)
    result = sum(values[:period]) / period

    for value in values[period:]:
        result = value * multiplier + result * (1 - multiplier)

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

    # Tamamen yatay fiyatlarda RSI 100 degil, notr 50 olmalidir.
    if average_gain == 0 and average_loss == 0:
        return 50.0

    if average_loss == 0:
        return 100.0

    if average_gain == 0:
        return 0.0

    rs = average_gain / average_loss
    return 100 - 100 / (1 + rs)


def calculate_atr(candles, period=14):
    if len(candles) < period + 1:
        return None

    ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]

        ranges.append(max(
            current["high"] - current["low"],
            abs(current["high"] - previous["close"]),
            abs(current["low"] - previous["close"]),
        ))

    values = ranges[-period:]
    return sum(values) / len(values)


def volume_ratio(candles, period=20):
    if len(candles) < period + 1:
        return None

    previous = candles[-period - 1:-1]
    average = sum(x["volume"] for x in previous) / len(previous)

    if average <= 0:
        return None

    return candles[-1]["volume"] / average


def analyze_timeframe(candles):
    if len(candles) < 50:
        return {
            "valid": False,
            "reason": f"Yetersiz kapanmis mum: {len(candles)}/50",
        }

    closes = [x["close"] for x in candles]
    price = closes[-1]

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    rsi = calculate_rsi(closes)
    atr = calculate_atr(candles)
    vol = volume_ratio(candles)

    if any(x is None for x in (ema20, ema50, rsi, atr, vol)):
        return {
            "valid": False,
            "reason": "Teknik gosterge hesaplanamadi",
        }

    if min(price, ema20, ema50) <= 0:
        return {
            "valid": False,
            "reason": "Gecersiz fiyat veya EMA",
        }

    atr_percent = atr / price * 100
    extension = (price - ema20) / ema20 * 100

    # Sonlu girdilerde bile ara hesaplar tasabilir (ornegin cok buyuk
    # fiyat/hacim degerleri). Gecersiz gostergeler sinyale donusmesin.
    derived_values = (
        price, ema20, ema50, rsi, atr, vol, atr_percent, extension,
    )
    if any(not math.isfinite(value) for value in derived_values):
        return {
            "valid": False,
            "reason": "Teknik gostergelerde sayisal tasma",
        }

    score = 50.0

    score += 12 if price > ema20 else -10
    score += 12 if ema20 > ema50 else -8

    if 50 <= rsi <= 65:
        score += 12
    elif RSI_MIN <= rsi <= RSI_MAX:
        score += 6
    elif rsi > RSI_MAX:
        score -= 12
    else:
        score -= 8

    if vol >= 1.5:
        score += 10
    elif vol >= 1.1:
        score += 7
    elif vol >= MIN_VOLUME_RATIO:
        score += 3
    else:
        score -= 10

    if extension > MAX_EMA_EXTENSION:
        score -= 15

    return {
        "valid": True,
        "score": round(clamp(score, 0, 100), 2),
        "price": price,
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi,
        "atr": atr,
        "atr_percent": atr_percent,
        "volume_ratio": vol,
        "extension": extension,
    }


# ============================================================
# SEMBOL ANALIZI
# ============================================================

def analyze_symbol_from_timeframes(symbol, daily_timeframe, four_timeframe, weekly_timeframe):
    result = {
        "symbol": symbol,
        "approved": False,
        "reason": "",
    }

    try:
        daily = daily_timeframe
        four = four_timeframe

        if not daily["valid"]:
            result["reason"] = "Gunluk: " + daily["reason"]
            return result

        if not four["valid"]:
            result["reason"] = "4 saatlik: " + four["reason"]
            return result

        weekly = weekly_timeframe
        weekly_ok = isinstance(weekly, dict) and weekly.get("valid") is True

        # Birleşik puanı filtrelerden önce hesapla ki reddedilen ama
        # ölçmeye değer adaylar da işlem açmadan gölge takibe alınabilsin.
        if weekly_ok:
            combined = (
                daily["score"] * DAILY_WEIGHT
                + four["score"] * FOUR_HOUR_WEIGHT
                + weekly["score"] * WEEKLY_WEIGHT
            )
        else:
            weight = DAILY_WEIGHT + FOUR_HOUR_WEIGHT
            combined = (
                daily["score"] * DAILY_WEIGHT
                + four["score"] * FOUR_HOUR_WEIGHT
            ) / weight

        result.update({
            "score": round(combined, 2),
            "price": four["price"],
            "daily_score": daily["score"],
            "four_hour_score": four["score"],
            "weekly_score": weekly["score"] if weekly_ok else None,
            "shadow_candidate": combined >= SHADOW_MIN_COMBINED_SCORE,
            "shadow_reason": "",
        })

        if daily["score"] < MIN_DAILY_SCORE:
            result["reason"] = "Gunluk puan yetersiz"
            result["shadow_reason"] = result["reason"]
            return result

        if four["score"] < MIN_4H_SCORE:
            result["reason"] = "4 saatlik puan yetersiz"
            result["shadow_reason"] = result["reason"]
            return result

        if daily["volume_ratio"] < MIN_VOLUME_RATIO:
            result["reason"] = "Gunluk hacim filtresi"
            result["shadow_reason"] = result["reason"]
            return result

        if four["volume_ratio"] < MIN_VOLUME_RATIO:
            result["reason"] = "4 saatlik hacim filtresi"
            result["shadow_reason"] = result["reason"]
            return result

        if daily["atr_percent"] > MAX_DAILY_ATR:
            result["reason"] = "Gunluk oynaklik siniri"
            result["shadow_reason"] = result["reason"]
            return result

        if four["atr_percent"] > MAX_4H_ATR:
            result["reason"] = "4 saatlik oynaklik siniri"
            result["shadow_reason"] = result["reason"]
            return result

        if daily["extension"] > MAX_EMA_EXTENSION:
            result["reason"] = "EMA20 uzama siniri"
            result["shadow_reason"] = result["reason"]
            return result

        if not RSI_MIN <= four["rsi"] <= RSI_MAX:
            result["reason"] = "RSI filtresi"
            result["shadow_reason"] = result["reason"]
            return result

        if weekly_ok and weekly["score"] < MIN_WEEKLY_SCORE:
            result["reason"] = "Haftalik puan yetersiz"
            result["shadow_reason"] = result["reason"]
            return result

        if combined < MIN_COMBINED_SCORE:
            result["reason"] = "Birlesik puan yetersiz"
            result["shadow_reason"] = result["reason"]
            return result

        price = four["price"]
        atr = four["atr"]

        stop = price - atr * 1.5
        target = price + atr * 2.0

        risk = price - stop
        reward = target - price

        costs = price * (FEE_RATE * 2 + SLIPPAGE_RATE * 2)

        net_reward = reward - costs
        net_risk = risk + costs

        rr = net_reward / net_risk if net_risk > 0 else 0

        if risk <= 0 or reward <= 0 or rr < MIN_NET_REWARD_RISK:
            result["reason"] = "Net odul/risk yetersiz"
            result["shadow_reason"] = result["reason"]
            return result

        result.update({
            "approved": True,
            "reason": "Onaylandi",
            "score": round(combined, 2),
            "price": price,
            "stop": stop,
            "target": target,
            "reward_risk": rr,
            "shadow_candidate": True,
            "shadow_reason": "Onayli AL adayi",
        })

        return result

    except Exception as error:
        result["reason"] = f"{type(error).__name__}: {error}"
        result["error"] = True
        return result



def analyze_symbol(symbol):
    result = {
        "symbol": symbol,
        "approved": False,
        "reason": "",
    }

    try:
        daily = analyze_timeframe(get_klines(symbol, "1d", 100))
        four = analyze_timeframe(get_klines(symbol, "4h", 100))
        if not daily["valid"] or not four["valid"]:
            weekly = {"valid": False, "reason": "Haftalik analiz atlandi"}
        else:
            weekly = analyze_timeframe(get_klines(symbol, "1w", 100))
        return analyze_symbol_from_timeframes(symbol, daily, four, weekly)
    except Exception as error:
        result["reason"] = f"{type(error).__name__}: {error}"
        result["error"] = True
        return result


# ============================================================
# STATE VE YEDEKLEME
# ============================================================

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
            "date": local_date(),
            "start_equity": STARTING_BALANCE,
            "locked": False,
        },
        "ledger": [],
        "last_scan": None,
        "accounting_frozen": False,
    }


def backup_state(suffix="backup"):
    if not os.path.exists(STATE_FILE):
        return None

    stamp = now_utc().strftime("%Y%m%dT%H%M%SZ")
    path = f"{STATE_FILE}.{suffix}.{stamp}"
    counter = 1

    while os.path.exists(path):
        path = f"{STATE_FILE}.{suffix}.{stamp}.{counter}"
        counter += 1

    shutil.copy2(STATE_FILE, path)
    return path


def normalize_state(state):
    if not isinstance(state, dict):
        raise ValueError("State sozluk formatinda degil.")

    required = ("cash", "positions", "initial_balance")

    for key in required:
        if key not in state:
            raise ValueError(f"State alanı eksik: {key}")

    state.setdefault("version", VERSION)
    state.setdefault("currency", "TRY")
    state.setdefault("closed_trades", [])
    state.setdefault("shadow", [])
    state.setdefault("ledger", [])
    state.setdefault("last_scan", None)
    state.setdefault("accounting_frozen", False)

    # Eski surumlerde kapanan islemler "trades" alanindaydi.
    # Yeni raporlama "closed_trades" kullandigi icin kayitlari bir kez aktar.
    legacy_trades = state.get("trades", [])
    if (
        not state.get("legacy_trades_migrated", False)
        and isinstance(legacy_trades, list)
        and legacy_trades
        and not state["closed_trades"]
    ):
        migrated = []
        for old in legacy_trades:
            if not isinstance(old, dict):
                continue
            pnl = safe_float(old.get("pnl", old.get("net_pnl")))
            cost = safe_float(old.get("cost"))
            record = dict(old)
            record["entry_price"] = safe_float(
                old.get("entry_price", old.get("entry"))
            )
            record["exit_price"] = safe_float(
                old.get("exit_price", old.get("exit"))
            )
            record["net_pnl"] = pnl
            record["proceeds"] = safe_float(
                old.get("proceeds"), cost + pnl
            )
            record["currency"] = old.get("currency", "TRY")
            migrated.append(record)

        state["closed_trades"] = migrated
        state["legacy_trades_migrated"] = True
        state["migration_notes"] = state.get("migration_notes", [])
        if isinstance(state["migration_notes"], list):
            state["migration_notes"].append(
                f"{len(migrated)} eski kapanmis islem yeni kayit yapisina aktarildi."
            )

    if not isinstance(state["positions"], dict):
        raise ValueError("Pozisyon kayitlari bozuk.")

    if not isinstance(state["closed_trades"], list):
        raise ValueError("Kapanan islemler bozuk.")

    if not isinstance(state["shadow"], list):
        raise ValueError("Golge kayitlari bozuk.")

    if not isinstance(state["ledger"], list):
        raise ValueError("Muhasebe kayitlari bozuk.")

    state["cash"] = strict_float(state["cash"], "cash")
    state["initial_balance"] = strict_float(
        state["initial_balance"],
        "initial_balance"
    )

    if state["cash"] < 0 or state["initial_balance"] <= 0:
        raise ValueError("Nakit veya baslangic bakiyesi gecersiz.")

    migrated_realized = sum(
        safe_float(x.get("net_pnl"))
        for x in state["closed_trades"]
        if isinstance(x, dict)
    )

    if state.get("legacy_trades_migrated", False):
        # 9.4 dosyasinda alan 0 olarak yazildigi icin eski toplamdan
        # dogrudan devralinamiyordu. Aktarilan 29 islemin net sonucu esastir.
        state["realized_pnl_total"] = migrated_realized
    elif "realized_pnl_total" not in state:
        state["realized_pnl_total"] = migrated_realized

    state["realized_pnl_total"] = strict_float(
        state["realized_pnl_total"],
        "realized_pnl_total"
    )

    # Eski muhasebe doneminden gelen ve islem kayitlariyla aciklanamayan
    # farki ayri kalem olarak tut. Nakit veya coin miktarina dokunma.
    if "legacy_accounting_adjustment" not in state:
        baseline = state.get("accounting_baseline")
        if isinstance(baseline, dict):
            baseline_cash = safe_float(baseline.get("cash"))
            baseline_realized = safe_float(
                baseline.get("closed_trade_result")
            )
            state["legacy_accounting_adjustment"] = (
                baseline_cash
                - state["initial_balance"]
                - baseline_realized
            )
        else:
            state["legacy_accounting_adjustment"] = safe_float(
                state.get("legacy_accounting_difference")
            )

    state["legacy_accounting_adjustment"] = strict_float(
        state["legacy_accounting_adjustment"],
        "legacy_accounting_adjustment"
    )

    for symbol, position in state["positions"].items():
        if (
            not isinstance(symbol, str)
            or not symbol.endswith("USDT")
            or len(symbol) <= 4
            or len(symbol) > 30
            or not symbol[:-4].isalnum()
        ):
            raise ValueError(f"{symbol!r} desteklenmeyen Spot sembol anahtari.")

        base_asset = symbol[:-4]
        if (
            base_asset in EXCLUDED_BASES
            or any(base_asset.endswith(suffix) for suffix in EXCLUDED_SUFFIXES)
        ):
            raise ValueError(f"{symbol} desteklenmeyen varlik turu.")

        if not isinstance(position, dict):
            raise ValueError(f"{symbol} pozisyon kaydi bozuk.")
        if position.get("symbol", symbol) != symbol:
            raise ValueError(f"{symbol} pozisyon sembol kimligi uyusmuyor.")

        for field in ("quantity", "cost", "entry_price"):
            if field not in position:
                raise ValueError(f"{symbol}: {field} eksik.")

            position[field] = strict_float(
                position[field],
                f"{symbol}.{field}"
            )

        if min(
            position["quantity"],
            position["cost"],
            position["entry_price"]
        ) <= 0:
            raise ValueError(f"{symbol}: pozisyon degerleri gecersiz.")

        position.setdefault("stop", position["entry_price"] * 0.97)
        position.setdefault("target", position["entry_price"] * 1.04)
        position.setdefault("highest_price", position["entry_price"])
        position.setdefault("opened", None)
        position.setdefault("entry_score", 0)
        position.setdefault("currency", "TRY")
        position.setdefault("quantity_unit", "BASE_ASSET")
        position.setdefault("entry_quote", "USDT")

        if "last_managed_candle_time" in position:
            last_managed = position["last_managed_candle_time"]
            if (
                isinstance(last_managed, bool)
                or not isinstance(last_managed, int)
                or last_managed < 0
            ):
                raise ValueError(
                    f"{symbol}: son yonetilen mum zamani gecersiz."
                )
        if "management_warning" in position:
            warning = position["management_warning"]
            if not isinstance(warning, str) or len(warning) > 200:
                raise ValueError(f"{symbol}: mum yonetim uyarisi gecersiz.")
        if "strategy_version" in position:
            strategy_version = position["strategy_version"]
            if (
                not isinstance(strategy_version, str)
                or not strategy_version.strip()
                or len(strategy_version) > 32
            ):
                raise ValueError(f"{symbol}: strateji surumu gecersiz.")
        if "stop_type" in position and position["stop_type"] not in (
            "STOP", "TRAILING_STOP"
        ):
            raise ValueError(f"{symbol}: stop turu gecersiz.")

        for field in ("stop", "target", "highest_price"):
            position[field] = strict_float(
                position[field],
                f"{symbol}.{field}"
            )

        if min(
            position["stop"],
            position["target"],
            position["highest_price"],
        ) <= 0:
            raise ValueError(f"{symbol}: stop, hedef ve zirve fiyatı pozitif olmalı.")

    if "daily" not in state:
        state["daily"] = {}

    if not isinstance(state["daily"], dict):
        raise ValueError("Gunluk kontrol kaydi bozuk.")

    daily = state["daily"]

    invested = sum(
        safe_float(x.get("cost"))
        for x in state["positions"].values()
    )

    daily.setdefault("date", local_date())
    daily.setdefault("start_equity", state["cash"] + invested)
    daily.setdefault("locked", False)

    daily["start_equity"] = strict_float(
        daily["start_equity"],
        "daily.start_equity"
    )

    if daily["start_equity"] <= 0:
        raise ValueError("Gunluk baslangic degeri gecersiz.")

    if not isinstance(daily["locked"], bool):
        raise ValueError("Gunluk kilit alani boolean degil.")

    return state


def load_state():
    if not os.path.exists(STATE_FILE):
        log("Yeni 100 TL sanal portfoy olusturuluyor.")
        return default_state()

    try:
        with open(STATE_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)

        state = normalize_state(state)

        log(
            f"State yuklendi. Eski surum: "
            f"{state.get('version', 'bilinmiyor')}"
        )

        # Eski state otomatik olarak sifirlanmaz.
        # Coin miktari otomatik olarak degistirilmez.
        return state

    except Exception as error:
        log(f"State yukleme hatasi: {error}")

        try:
            backup = backup_state("corrupt")
        except Exception as backup_error:
            backup = None
            log(f"Yedekleme hatasi: {backup_error}")

        if backup:
            raise RuntimeError(
                f"State okunamadi. Orijinal dosya korundu. "
                f"Yedek: {backup}. Yeni portfoy olusturulmadi."
            )

        raise RuntimeError(
            "State okunamadi ve yedeklenemedi. "
            "Yeni portfoy olusturulmadi."
        )


def save_state(state):
    state = normalize_state(state)

    state["version"] = VERSION
    state["currency"] = "TRY"
    state["last_scan"] = timestamp()

    temporary = STATE_FILE + ".tmp"

    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(
            state,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False
        )
        file.flush()
        os.fsync(file.fileno())

    os.replace(temporary, STATE_FILE)


# ============================================================
# PORTFOY DEGERLEME VE MUTABAKAT
# ============================================================

def check_position_price(position, price):
    if not isinstance(position, dict):
        return False, "Pozisyon kaydi gecersiz"

    try:
        entry = strict_float(position.get("entry_price"), "position.entry_price")
        price = strict_float(price, "current_price")
    except ValueError:
        return False, "Gecersiz giris veya guncel fiyat"

    if entry <= 0 or price <= 0:
        return False, "Gecersiz giris veya guncel fiyat"

    ratio = price / entry

    if ratio < MIN_SAFE_PRICE_RATIO:
        return False, "Fiyat girisin %5'inden dusuk"

    if ratio > MAX_SAFE_PRICE_RATIO:
        return False, "Fiyat girisin 20 katindan yuksek"

    return True, ""


def portfolio_snapshot(state, usdttry):
    state = normalize_state(state)

    try:
        usdttry = strict_float(usdttry, "usdttry")
    except ValueError:
        raise ValueError("USDT/TRY kuru gecersiz.")

    if usdttry <= 0:
        raise ValueError("USDT/TRY kuru gecersiz.")

    cash = state["cash"]
    market_value = 0.0
    cost_basis = 0.0
    unrealized = 0.0

    details = []
    anomalies = []

    for symbol, position in state["positions"].items():
        try:
            price = strict_float(get_current_price(symbol), f"{symbol}.price")
        except ValueError:
            raise ValueError(f"{symbol}: piyasa fiyati gecersiz.")

        if price <= 0:
            raise ValueError(f"{symbol}: piyasa fiyati pozitif degil.")

        quantity = position["quantity"]
        cost = position["cost"]

        # Coin * USDT fiyati * TL kuru = TL piyasa degeri.
        value = quantity * price * usdttry
        position_unrealized = value - cost

        if not all(math.isfinite(x) for x in (value, position_unrealized)):
            raise ValueError(f"{symbol}: piyasa degeri sonlu degil.")

        safe, warning = check_position_price(position, price)

        next_market_value = market_value + value
        next_cost_basis = cost_basis + cost
        next_unrealized = unrealized + position_unrealized
        if not all(math.isfinite(x) for x in (
            next_market_value, next_cost_basis, next_unrealized
        )):
            raise ValueError("Portfoy toplamlarinda sayisal tasma.")

        market_value = next_market_value
        cost_basis = next_cost_basis
        unrealized = next_unrealized

        detail = {
            "symbol": symbol,
            "price": price,
            "quantity": quantity,
            "cost": cost,
            "value": value,
            "unrealized": position_unrealized,
            "entry_price": position["entry_price"],
            "price_safe": safe,
            "price_warning": warning,
        }

        details.append(detail)

        if not safe:
            anomalies.append(detail)

    equity = cash + market_value
    if not math.isfinite(equity):
        raise ValueError("Portfoy toplam ozsermayesi sonlu degil.")

    return {
        "cash": cash,
        "market_value": market_value,
        "cost_basis": cost_basis,
        "unrealized": unrealized,
        "equity": equity,
        "details": details,
        "anomalies": anomalies,
    }


def reconcile_portfolio(state, snapshot):
    if not isinstance(state, dict) or not isinstance(snapshot, dict):
        raise ValueError("Portfoy mutabakat girdileri bozuk.")

    try:
        initial = strict_float(state.get("initial_balance"), "initial_balance")
        realized = strict_float(
            state.get("realized_pnl_total"), "realized_pnl_total"
        )
        legacy_adjustment = strict_float(
            state.get("legacy_accounting_adjustment", 0.0),
            "legacy_accounting_adjustment",
        )
        unrealized = strict_float(snapshot.get("unrealized"), "snapshot.unrealized")
        actual = strict_float(snapshot.get("equity"), "snapshot.equity")
        cash = strict_float(snapshot.get("cash"), "snapshot.cash")
        cost_basis = strict_float(snapshot.get("cost_basis"), "snapshot.cost_basis")
    except ValueError:
        raise ValueError("Portfoy mutabakatinda gecersiz sayisal veri.")

    expected = initial + realized + legacy_adjustment + unrealized
    difference = actual - expected

    # Eski donem farki ayri ve gorunur bir muhasebe kalemidir.
    # Acilis/kapanis kontrolu bu kalem dahil yapilir.
    accounting_difference = (
        cash + cost_basis - initial - realized - legacy_adjustment
    )

    if not all(math.isfinite(value) for value in (
        expected, actual, difference, accounting_difference
    )):
        raise ValueError("Portfoy mutabakatinda sayisal tasma.")

    ok = (
        abs(difference) <= RECONCILIATION_TOLERANCE
        and abs(accounting_difference) <= RECONCILIATION_TOLERANCE
    )

    return {
        "expected": expected,
        "actual": actual,
        "difference": difference,
        "accounting_difference": accounting_difference,
        "legacy_accounting_adjustment": legacy_adjustment,
        "ok": ok,
    }


# ============================================================
# GUNLUK ZARAR KILIDI
# ============================================================

def update_daily_state(state, equity):
    if not isinstance(state, dict) or not isinstance(state.get("daily"), dict):
        raise ValueError("Gunluk portfoy kaydi bozuk.")

    daily = state["daily"]
    today = local_date()

    try:
        equity = strict_float(equity, "daily.equity")
        start = strict_float(daily.get("start_equity"), "daily.start_equity")
    except ValueError:
        raise ValueError("Gunluk portfoy degerleri gecersiz.")

    if equity <= 0 or start <= 0:
        raise ValueError("Gunluk portfoy degerleri pozitif olmali.")

    migrated = daily.get("istanbul_date_migrated", False)
    if not isinstance(migrated, bool):
        raise ValueError("Gunluk tarih gecis bayragi bozuk.")

    # Yeni gunun baslangic degerini ve degisimi, state'i degistirmeden
    # once hesapla. Gecersiz veri gunluk kilidi yanlislikla sifirlamasin.
    new_day = migrated and daily.get("date") != today
    effective_start = equity if new_day else start
    change = (equity - effective_start) / effective_start * 100

    if not math.isfinite(change):
        raise ValueError("Gunluk portfoy degisimi sonlu degil.")

    # 9.5 ve onceki surumler UTC tarihi kullaniyordu. Ilk geciste
    # aktif zarar kilidi ve baslangic bakiyesi korunur.
    if not migrated:
        daily["date"] = today
        daily["istanbul_date_migrated"] = True
    elif new_day:
        daily["date"] = today
        daily["start_equity"] = equity
        daily["locked"] = False

    if change <= -(DAILY_LOSS_LIMIT * 100):
        daily["locked"] = True

    return change


# ============================================================
# YENI POZISYON ACMA GUVENLIK NEDENI
# ============================================================

def new_entry_block_reason(state, reconciliation, snapshot, management_allowed):
    """Yeni pozisyonun neden engellendigini acik ve test edilebilir dondurur."""
    if not reconciliation.get("ok", False):
        return "Portfoy mutabakati basarisiz"
    if snapshot.get("anomalies"):
        return "Fiyat anomalisi guvenlik kilidi aktif"
    if not management_allowed:
        return "Muhasebe/pozisyon yonetimi guvenlik kilidi aktif"
    if state.get("accounting_frozen", False):
        return "Muhasebe guvenlik kilidi aktif"
    if state.get("daily", {}).get("locked", False):
        return "Gunluk zarar limiti kilidi aktif"
    return None


# ============================================================
# SANAL ISLEMLER
# ============================================================

def open_position(state, signal, usdttry, equity):
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Gercek emirler kapali.")

    if not isinstance(state, dict) or not isinstance(signal, dict):
        return False
    if not isinstance(state.get("positions"), dict) or not isinstance(state.get("ledger"), list):
        return False

    symbol = signal.get("symbol")
    if not isinstance(symbol, str):
        return False
    symbol = symbol.strip().upper()
    if (
        not symbol.endswith("USDT")
        or len(symbol) <= 4
        or len(symbol) > 30
        or not symbol[:-4].isalnum()
    ):
        return False
    base_asset = symbol[:-4]
    if (
        base_asset in EXCLUDED_BASES
        or any(base_asset.endswith(suffix) for suffix in EXCLUDED_SUFFIXES)
        # Binance bStocks gibi tokenize menkul kiymetler kripto evrenine girmez.
        or (base_asset.endswith("B") and base_asset not in CRYPTO_BASES_ENDING_B)
    ):
        return False

    # Savunma-derinligi: fonksiyon dogrudan cagrilsa bile gunluk zarar
    # veya muhasebe kilidi asla atlanamaz. Eksik/bozuk kilit state'i fail-closed.
    daily_state = state.get("daily")
    if (
        state.get("accounting_frozen") is not False
        or not isinstance(daily_state, dict)
        or daily_state.get("locked") is not False
    ):
        return False

    if symbol in state["positions"]:
        return False
    if len(state["positions"]) >= MAX_OPEN_POSITIONS:
        return False

    try:
        signal_price = strict_float(signal.get("price"), "signal.price")
        stop = strict_float(signal.get("stop"), "signal.stop")
        target = strict_float(signal.get("target"), "signal.target")
        score = strict_float(signal.get("score"), "signal.score")
        cash = strict_float(state.get("cash"), "cash")
        usdttry = strict_float(usdttry, "usdttry")
        equity = strict_float(equity, "equity")
    except ValueError:
        return False

    if (
        signal_price <= 0 or stop <= 0 or stop >= signal_price
        or target <= signal_price or not 0 <= score <= 100
    ):
        return False
    if cash <= 0 or usdttry <= 0 or equity <= 0:
        return False

    # Sinyal son kapanmis 4 saatlik mumdan gelir; 15 dakikalik taramada
    # bu fiyat saatlerce eski olabilir. Girisi guncel Spot fiyatindan yap.
    try:
        price = strict_float(get_current_price(symbol), "current_price")
    except (RuntimeError, ValueError, TypeError) as error:
        # Gecici API/bolge erisim hatasi tarayiciyi dusurmesin; bu turda
        # guvenli sekilde yeni pozisyon acma.
        log(f"Guncel fiyat alinamadi, giris atlandi: {symbol} | {error}")
        return False

    # Fiyat stop/hedef seviyesini coktan gecmisse eski sinyali kovalamayi
    # reddet. Aralik icindeyse kalan net odul/risk oranini tekrar hesapla.
    if price <= stop or price >= target:
        log(
            f"Eski sinyal reddedildi: {symbol} | "
            f"Guncel fiyat {price:.8f}, stop {stop:.8f}, hedef {target:.8f}"
        )
        return False

    risk = price - stop
    reward = target - price
    costs = price * (FEE_RATE * 2 + SLIPPAGE_RATE * 2)
    net_reward = reward - costs
    net_risk = risk + costs
    reward_risk = net_reward / net_risk if net_risk > 0 else 0

    if (
        risk <= 0 or reward <= 0
        or not math.isfinite(reward_risk)
        or reward_risk < MIN_NET_REWARD_RISK
    ):
        log(f"Guncel fiyatla net odul/risk yetersiz: {symbol}")
        return False

    stop_percent = risk / price
    if not math.isfinite(stop_percent) or stop_percent <= 0:
        return False

    risk_budget = equity * RISK_PER_TRADE
    risk_amount = risk_budget / stop_percent
    amount_tl = min(MAX_TRADE_AMOUNT, cash, risk_amount)
    if not all(math.isfinite(value) for value in (risk_budget, risk_amount, amount_tl)):
        return False
    if amount_tl <= 0:
        return False

    amount_usdt = amount_tl / usdttry
    execution_price = price * (1 + SLIPPAGE_RATE)
    quantity_before_fee = amount_usdt / execution_price
    quantity = quantity_before_fee * (1 - FEE_RATE)
    if not all(math.isfinite(value) and value > 0 for value in (
        amount_usdt, execution_price, quantity_before_fee, quantity
    )):
        return False

    new_cash = cash - amount_tl
    if not math.isfinite(new_cash) or new_cash < 0:
        return False

    opened_at = timestamp()
    last_managed_candle_time = initial_last_managed_candle_time(opened_at)
    if last_managed_candle_time is None:
        log(f"Pozisyon acilis zamani dogrulanamadi: {symbol}")
        return False

    state["cash"] = new_cash
    state["positions"][symbol] = {
        "symbol": symbol,
        "entry_price": execution_price,
        "quantity": quantity,
        "cost": amount_tl,
        "stop": stop,
        "stop_type": "STOP",
        "strategy_version": STRATEGY_VERSION,
        "target": target,
        "opened": opened_at,
        "entry_score": score,
        "highest_price": execution_price,
        "last_managed_candle_time": last_managed_candle_time,
        "currency": "TRY",
        "quantity_unit": "BASE_ASSET",
        "entry_quote": "USDT",
    }

    state["ledger"].append({
        "type": "OPEN",
        "symbol": symbol,
        "amount": amount_tl,
        "quantity": quantity,
        "execution_price": execution_price,
        "strategy_version": STRATEGY_VERSION,
        "currency": "TRY",
        "time": opened_at,
    })
    state["ledger"] = state["ledger"][-MAX_LEDGER_RECORDS:]
    return True

def close_position(state, symbol, price, reason, usdttry):
    if not isinstance(state, dict):
        return False
    positions = state.get("positions")
    closed_trades = state.get("closed_trades")
    ledger = state.get("ledger")
    if not isinstance(positions, dict):
        return False
    if not isinstance(closed_trades, list) or not isinstance(ledger, list):
        return False
    if (
        not isinstance(symbol, str)
        or not symbol.endswith("USDT")
        or len(symbol) <= 4
        or len(symbol) > 30
        or not symbol[:-4].isalnum()
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        return False

    position = positions.get(symbol)
    if (
        isinstance(position, dict)
        and position.get("symbol", symbol) != symbol
    ):
        return False
    if not isinstance(position, dict):
        return False

    # Tum girdileri ve sonraki bakiyeleri mutasyondan once dogrula.
    try:
        price = strict_float(price, "exit_price")
        usdttry = strict_float(usdttry, "usdttry")
        entry_price = strict_float(position.get("entry_price"), "position.entry_price")
        quantity = strict_float(position.get("quantity"), "position.quantity")
        cost = strict_float(position.get("cost"), "position.cost")
        cash = strict_float(state.get("cash"), "cash")
        realized_pnl = strict_float(
            state.get("realized_pnl_total"), "realized_pnl_total"
        )
    except ValueError:
        return False

    if (
        price <= 0 or usdttry <= 0 or entry_price <= 0
        or quantity <= 0 or cost <= 0
    ):
        return False

    execution_price = price * (1 - SLIPPAGE_RATE)
    gross_tl = quantity * execution_price * usdttry
    fee_tl = gross_tl * FEE_RATE
    proceeds = gross_tl - fee_tl
    pnl = proceeds - cost
    new_cash = cash + proceeds
    new_realized_pnl = realized_pnl + pnl

    if not all(math.isfinite(value) for value in (
        execution_price, gross_tl, fee_tl, proceeds, pnl,
        new_cash, new_realized_pnl,
    )):
        return False
    if execution_price <= 0 or proceeds < 0:
        return False

    closed_at = timestamp()
    record = {
        "symbol": symbol,
        "entry_price": entry_price,
        "exit_price": execution_price,
        "quantity": quantity,
        "cost": cost,
        "proceeds": proceeds,
        "net_pnl": pnl,
        "reason": reason,
        "opened": position.get("opened"),
        "closed": closed_at,
        "currency": "TRY",
        "usdttry_at_close": usdttry,
        "execution_warning": position.get("management_warning", ""),
        "strategy_version": position.get(
            "strategy_version", "legacy_unversioned"
        ),
    }
    ledger_record = {
        "type": "CLOSE",
        "symbol": symbol,
        "amount": proceeds,
        "pnl": pnl,
        "quantity": quantity,
        "strategy_version": position.get(
            "strategy_version", "legacy_unversioned"
        ),
        "currency": "TRY",
        "time": closed_at,
    }

    # Butun hesaplamalar tamamlandi; artik atomik sekilde durumu guncelle.
    state["cash"] = new_cash
    closed_trades.append(record)
    state["realized_pnl_total"] = new_realized_pnl
    ledger.append(ledger_record)
    state["closed_trades"] = closed_trades[-MAX_CLOSED_TRADES:]
    state["ledger"] = ledger[-MAX_LEDGER_RECORDS:]
    del positions[symbol]
    return True


def manage_positions(state, usdttry):
    """Manage paper exits from every closed 15m candle, not just its close."""
    changed = False
    now_ms = int(time.time() * 1000)
    current_bucket = (now_ms // PAPER_EXIT_INTERVAL_MS) * PAPER_EXIT_INTERVAL_MS
    latest_expected_candle = current_bucket - PAPER_EXIT_INTERVAL_MS

    for symbol in list(state["positions"].keys()):
        position = state["positions"].get(symbol)
        if not isinstance(position, dict):
            log(f"Pozisyon kaydi bozuk: {symbol}")
            continue

        try:
            last_managed = position.get("last_managed_candle_time")
            if last_managed is not None:
                if (
                    isinstance(last_managed, bool)
                    or not isinstance(last_managed, int)
                    or last_managed < 0
                ):
                    raise ValueError("Son yonetilen mum zamani gecersiz.")
            else:
                last_managed = initial_last_managed_candle_time(
                    position.get("opened")
                )

            if last_managed is None:
                # Eski/bozuk acilis zamani olan pozisyonlarda yalnizca son
                # kapanmis mum kullanilir; gecmise dair veri uydurulmaz.
                log(
                    f"Pozisyon acilis zamani eksik: {symbol} | "
                    "Yalnizca son kapanmis mum kontrol edilecek."
                )
                candles = get_klines(
                    symbol,
                    PAPER_EXIT_INTERVAL,
                    limit=2,
                )
                if not candles:
                    continue
                last_managed = candles[-1]["time"] - PAPER_EXIT_INTERVAL_MS
            else:
                candles = get_klines_since(
                    symbol,
                    PAPER_EXIT_INTERVAL,
                    last_managed + PAPER_EXIT_INTERVAL_MS,
                    max_pages=PAPER_EXIT_MAX_PAGES,
                )

            if not candles:
                continue

            if candles[-1]["time"] < latest_expected_candle:
                warning = (
                    "En son kapanmis 15m mum guncel degil; "
                    "pozisyon yonetimi bu turda atlandi."
                )
                if position.get("management_warning") != warning:
                    position["management_warning"] = warning
                    changed = True
                log(f"MUM GECMISI EKSİK: {symbol} | {warning}")
                continue

            entry = strict_float(
                position.get("entry_price"),
                "position.entry_price",
            )
            old_highest = strict_float(
                position.get("highest_price"),
                "position.highest_price",
            )
            old_stop = strict_float(position.get("stop"), "position.stop")
            target = strict_float(position.get("target"), "position.target")
            stop_type = position.get("stop_type", "STOP")
            if stop_type not in ("STOP", "TRAILING_STOP"):
                raise ValueError("Pozisyon stop turu gecersiz")
            if min(entry, old_highest, old_stop, target) <= 0:
                raise ValueError("Pozisyon yonetim fiyatlari pozitif olmali")

            for candle in candles:
                candle_time = candle.get("time")
                if (
                    isinstance(candle_time, bool)
                    or not isinstance(candle_time, int)
                    or candle_time <= last_managed
                ):
                    continue

                expected_candle_time = last_managed + PAPER_EXIT_INTERVAL_MS
                if candle_time > expected_candle_time:
                    gap_bars = max(
                        1,
                        (candle_time - expected_candle_time)
                        // PAPER_EXIT_INTERVAL_MS,
                    )
                    warning = (
                        f"15m mum verisinde {gap_bars} mumluk zaman boslugu; "
                        "ara fiyat hareketleri tam dogrulanamadi."
                    )
                    if position.get("management_warning") != warning:
                        position["management_warning"] = warning
                        changed = True
                    log(f"MUM VERI BOSLUGU: {symbol} | {warning}")

                candle_prices = {}
                for field in ("open", "high", "low", "close"):
                    candle_prices[field] = strict_float(
                        candle.get(field),
                        f"{symbol}.candle.{field}",
                    )

                open_price = candle_prices["open"]
                high_price = candle_prices["high"]
                low_price = candle_prices["low"]
                close_price = candle_prices["close"]

                if (
                    min(open_price, high_price, low_price, close_price) <= 0
                    or high_price < max(open_price, close_price, low_price)
                    or low_price > min(open_price, close_price)
                ):
                    raise ValueError("15m mum OHLC tutarsiz")

                safe = True
                warning = ""
                for field in ("open", "high", "low", "close"):
                    safe, warning = check_position_price(
                        position,
                        candle_prices[field],
                    )
                    if not safe:
                        break
                if not safe:
                    management_warning = (
                        "15m mum fiyat anomalisi; otomatik cikis kontrolu atlandi."
                    )
                    if position.get("management_warning") != management_warning:
                        position["management_warning"] = management_warning
                        changed = True
                    log(
                        f"FIYAT ANOMALISI: {symbol} | {warning} | "
                        f"Mum {candle_time}; otomatik kapatma yapilmadi."
                    )
                    break

                close_reason = None
                exit_price = None

                # Gap acilisinda emir seviyesi yerine acilis fiyati kullanilir.
                if open_price <= old_stop:
                    close_reason = stop_type
                    exit_price = open_price
                elif open_price >= target:
                    close_reason = "HEDEF"
                    exit_price = target
                elif low_price <= old_stop and high_price >= target:
                    # Ayni mumda iki seviye de gorulurse stop once varsayilir.
                    close_reason = stop_type
                    exit_price = old_stop
                elif low_price <= old_stop:
                    close_reason = stop_type
                    exit_price = old_stop
                elif high_price >= target:
                    close_reason = "HEDEF"
                    exit_price = target
                else:
                    new_highest = max(old_highest, high_price)
                    new_stop = old_stop
                    new_stop_type = stop_type
                    change = (new_highest - entry) / entry * 100

                    if change >= PAPER_TRAILING_ACTIVATION_PERCENT:
                        trailing = new_highest * (
                            1 - PAPER_TRAILING_DISTANCE_PERCENT
                        )
                        new_stop = max(old_stop, trailing)
                        if new_stop > old_stop:
                            new_stop_type = "TRAILING_STOP"
                        # Yeni trailing stop ayni mumun yuksek seviyesinden
                        # sonra etkinlesmis olabilir; mum ici sira bilinmedigi
                        # icin dusuk seviye stopu gorurse konservatif kapat.
                        if low_price <= new_stop:
                            close_reason = new_stop_type
                            exit_price = new_stop

                if close_reason:
                    if close_position(
                        state,
                        symbol,
                        exit_price,
                        close_reason,
                        usdttry,
                    ):
                        changed = True
                    else:
                        log(
                            f"Pozisyon kapatma reddedildi: {symbol} | "
                            "Muhasebe dogrulamasi basarisiz."
                        )
                    break

                if (
                    new_highest != old_highest
                    or new_stop != old_stop
                    or new_stop_type != stop_type
                ):
                    position["highest_price"] = new_highest
                    position["stop"] = new_stop
                    position["stop_type"] = new_stop_type
                    old_highest = new_highest
                    old_stop = new_stop
                    stop_type = new_stop_type

                position["last_managed_candle_time"] = candle_time
                last_managed = candle_time
                changed = True

        except Exception as error:
            warning = (
                "15m mum verisi dogrulanamadi "
                f"({type(error).__name__}); pozisyon cikisi kontrol edilemedi."
            )
            if (
                isinstance(position, dict)
                and position.get("management_warning") != warning
            ):
                position["management_warning"] = warning
                changed = True
            log(f"Pozisyon kontrol hatasi {symbol}: {error}")

    if changed:
        save_state(state)

    return changed


# ============================================================
# GOLGE SINYAL TAKIBI
# ============================================================

def classify_btc_market_regime(candles):
    """Classify closed BTC 4h candles for descriptive shadow cohorts only."""
    if not isinstance(candles, list) or len(candles) < 60:
        return "unknown"

    try:
        closes = [strict_float(row.get("close"), "btc.close") for row in candles]
        if any(value <= 0 for value in closes):
            return "unknown"
        current = closes[-1]
        fast = ema(closes, 20)
        slow = ema(closes, 50)
        atr = calculate_atr(candles, 14)
        if atr is None or current <= 0:
            return "unknown"
        if current > fast > slow:
            trend = "bull"
        elif current < fast < slow:
            trend = "bear"
        else:
            trend = "sideways"
        atr_percent = atr / current * 100
        volatility = "high_vol" if atr_percent >= 1.5 else "normal_vol"
        return f"{trend}_{volatility}"
    except (TypeError, ValueError, OverflowError, KeyError):
        return "unknown"


def add_shadow_signal(state, signal, market_regime="unknown"):
    if not isinstance(state, dict) or not isinstance(signal, dict):
        return False
    if not isinstance(state.get("shadow"), list):
        state["shadow"] = []

    symbol = str(signal.get("symbol") or "").strip().upper()
    try:
        price = strict_float(signal.get("price"), "shadow.price")
        score = strict_float(signal.get("score"), "shadow.score")
        now_epoch = strict_float(time.time(), "shadow.created_epoch")
    except ValueError:
        return False

    # Bozuk/eksik adaylar performans orneklemine alinmaz.
    if not symbol or price <= 0 or not 0 <= score <= 100 or now_epoch <= 0:
        return False

    kind = "approved" if signal.get("approved") else "rejected_near_miss"

    # Ayni sembol ve ayni sinyal sinifi icin 4 saatlik tekrar taramalari
    # tek gozlem say. Ancak reddedilen aday sonradan onaylanirsa bu yeni
    # ve farkli bir strateji olayi oldugundan olcumunu bastirma.
    for existing in reversed(state["shadow"]):
        if not isinstance(existing, dict):
            continue
        existing_symbol = str(existing.get("symbol") or "").strip().upper()
        if existing_symbol != symbol:
            continue
        existing_kind = existing.get("kind", "approved")
        if existing_kind != kind:
            continue
        try:
            created = strict_float(
                existing.get("created_epoch"), "shadow.existing.created_epoch"
            )
        except ValueError:
            continue
        if created > 0 and 0 <= now_epoch - created < 4 * 3600:
            return False

    rejection_reason = (
        "Onayli AL adayi" if kind == "approved"
        else str(signal.get("shadow_reason") or signal.get("reason") or "Bilinmeyen red nedeni")[:100]
    )
    if score < 55:
        score_band = "<55"
    elif score < 60:
        score_band = "55-59"
    elif score < 65:
        score_band = "60-64"
    elif score < 70:
        score_band = "65-69"
    elif score < 75:
        score_band = "70-74"
    elif score < 80:
        score_band = "75-79"
    else:
        score_band = "80+"

    state["shadow"].append({
        "symbol": symbol,
        "entry_price": price,
        "score": score,
        "score_band": score_band,
        "kind": kind,
        "rejection_reason": rejection_reason,
        "market_regime": (
            market_regime if isinstance(market_regime, str)
            and market_regime in {
                "bull_high_vol", "bull_normal_vol",
                "bear_high_vol", "bear_normal_vol",
                "sideways_high_vol", "sideways_normal_vol",
            } else "unknown"
        ),
        "created": timestamp(),
        "created_epoch": now_epoch,
        "measurements": {},
    })

    state["shadow"] = state["shadow"][-MAX_SHADOW_RECORDS:]
    return True


def get_shadow_historical_price(symbol, target_epoch):
    """Return the nearest closed 1m candle close to a missed shadow target."""
    target_ms = int(round(target_epoch * 1000))
    minute_start = (target_ms // 60000) * 60000
    start_time = max(0, minute_start - 60000)
    candles = get_klines(
        symbol, "1m", limit=3, start_time=start_time
    )
    candidates = []
    current_ms = int(time.time() * 1000)
    for candle in candles:
        close_epoch = (candle["time"] + 59999) / 1000
        difference = abs(close_epoch - target_epoch)
        # Never use a candle that closes after the target: that would
        # introduce look-ahead bias into historical signal evaluation.
        if close_epoch > target_epoch or close_epoch * 1000 >= current_ms:
            continue
        if difference <= 60:
            candidates.append((difference, close_epoch, candle["close"]))
    if not candidates:
        return None
    _, close_epoch, price = min(candidates, key=lambda item: item[0])
    return price, close_epoch


def update_shadow(state):
    current = time.time()
    due_items = []
    historical_due = []

    if not isinstance(state.get("shadow"), list):
        state["shadow"] = []
        return

    if not math.isfinite(SHADOW_MEASUREMENT_DELAY_HOURS) or SHADOW_MEASUREMENT_DELAY_HOURS < 0:
        raise ValueError("Golge olcum toleransi gecersiz.")

    # Bir ufkun hedef saatinden cok gec kalindiysa, bugunku fiyati
    # geriye donuk 4h/12h gibi etiketlemeyiz. O ufuk "missed" olur.
    for item in state["shadow"]:
        if not isinstance(item, dict):
            continue

        try:
            entry = strict_float(item.get("entry_price"), "shadow.entry_price")
            created = strict_float(item.get("created_epoch"), "shadow.created_epoch")
        except ValueError:
            continue
        if entry <= 0 or created <= 0:
            continue

        measurements = item.get("measurements")
        if not isinstance(measurements, dict):
            measurements = {}
            item["measurements"] = measurements

        elapsed = max(0.0, current - created)
        due_horizons = []
        for horizon, hours in SHADOW_HORIZONS.items():
            existing_measurement = measurements.get(horizon)
            if isinstance(existing_measurement, dict):
                status = existing_measurement.get("status")
                if status == "measured":
                    raw_existing = existing_measurement.get("net_change_percent")
                elif status is None:
                    raw_existing = existing_measurement.get(
                        "net_change_percent",
                        existing_measurement.get("change_percent")
                    )
                else:
                    raw_existing = None
                existing_value = None
                if not isinstance(raw_existing, bool):
                    try:
                        candidate_value = float(raw_existing)
                        if math.isfinite(candidate_value) and candidate_value > -100.0:
                            existing_value = candidate_value
                    except (TypeError, ValueError, OverflowError):
                        pass
                # Gecerli olcumler ve kacirilmis ufuklar terminaldir.
                # Bozuk/yarim kalmis kayitlar tekrar olculebilir.
                if status == "missed":
                    continue
                if existing_value is not None and status in (None, "measured"):
                    continue
            measurements.pop(horizon, None)
            target_seconds = hours * 3600
            delay_seconds = SHADOW_MEASUREMENT_DELAY_HOURS * 3600
            if target_seconds <= elapsed <= target_seconds + delay_seconds:
                due_horizons.append(horizon)
            elif elapsed > target_seconds + delay_seconds:
                historical_due.append((
                    item, horizon, created + hours * 3600, created
                ))

        if due_horizons:
            due_items.append((item, due_horizons, elapsed / 3600))

    # Bound recovery work after a long outage; process oldest targets first
    # and leave the remainder pending for the next scheduled scan.
    historical_due.sort(key=lambda entry: entry[2])
    deferred_historical = max(
        0, len(historical_due) - MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN
    )
    historical_due = historical_due[:MAX_SHADOW_HISTORICAL_BACKFILLS_PER_RUN]
    if deferred_historical:
        log(
            f"Golge gecmis olcum kuyrugu: {deferred_historical} hedef "
            "sonraki taramalara birakildi."
        )

    prices = {}
    if due_items:
        # Hedef penceresi icindeki olcumler tek toplu fiyat sorgusunu kullanir.
        try:
            ticker_data = api_get("/api/v3/ticker/price")
            if not isinstance(ticker_data, list):
                raise ValueError("Toplu fiyat cevabi liste degil.")

            for row in ticker_data:
                if not isinstance(row, dict) or not row.get("symbol"):
                    continue
                try:
                    price = strict_float(row.get("price"), "shadow.ticker.price")
                except ValueError:
                    continue
                if price > 0:
                    prices[str(row["symbol"]).upper()] = price
        except Exception as error:
            log(f"Golge toplu fiyat sorgusu basarisiz: {error}")
            prices = {}

    if not due_items and not historical_due:
        return

    entry_cost_factor = 1 + FEE_RATE + SLIPPAGE_RATE
    exit_proceeds_factor = 1 - FEE_RATE - SLIPPAGE_RATE
    if entry_cost_factor <= 0 or exit_proceeds_factor <= 0:
        raise ValueError("Golge komisyon/kayma katsayisi gecersiz.")

    round_trip_cost = (
        1 - exit_proceeds_factor / entry_cost_factor
    ) * 100

    for item, due_horizons, elapsed_hours in due_items:
        symbol = str(item.get("symbol") or "").upper()
        price = prices.get(symbol, 0.0)
        try:
            entry = strict_float(item.get("entry_price"), "shadow.entry_price")
        except ValueError:
            log(f"Golge olcum icin giris fiyati gecersiz: {symbol}")
            continue

        if price <= 0 or entry <= 0:
            log(f"Golge olcum icin fiyat bulunamadi: {symbol}")
            continue

        gross_change = (price - entry) / entry * 100
        # Giriste alis, cikista satis komisyonu ve kayma uygulanir.
        net_change = (
            price * exit_proceeds_factor
            / (entry * entry_cost_factor) - 1
        ) * 100
        measurements = item.setdefault("measurements", {})

        for horizon in due_horizons:
            target_hours = SHADOW_HORIZONS[horizon]
            measurements[horizon] = {
                "status": "measured",
                "price": price,
                "change_percent": gross_change,
                "net_change_percent": net_change,
                "estimated_round_trip_cost_percent": round_trip_cost,
                "target_hours": target_hours,
                "actual_elapsed_hours": elapsed_hours,
                "delay_minutes": max(0.0, elapsed_hours - target_hours) * 60,
                "measurement_source": "current_ticker",
                "measured": timestamp(),
                "measured_epoch": current,
            }

    # Is akisi hedef penceresini kacirdiysa, bugunku fiyati gecmise
    # etiketlemek yerine hedef saate en yakin kapanmis 1m mumunu kullan.
    historical_cache = {}
    for item, horizon, target_epoch, created_epoch in historical_due:
        symbol = str(item.get("symbol") or "").upper()
        cache_key = (symbol, int(round(target_epoch)))
        if cache_key not in historical_cache:
            try:
                historical_cache[cache_key] = get_shadow_historical_price(
                    symbol, target_epoch
                )
            except Exception as error:
                log(f"Golge gecmis mum sorgusu basarisiz: {symbol} {horizon}: {error}")
                historical_cache[cache_key] = None

        historical = historical_cache[cache_key]
        measurements = item.setdefault("measurements", {})
        target_hours = SHADOW_HORIZONS[horizon]
        if historical is None:
            measurements[horizon] = {
                "status": "missed",
                "target_hours": target_hours,
                "actual_elapsed_hours": max(0.0, current - created_epoch) / 3600,
                "reason": "historical_candle_unavailable",
                "recorded": timestamp(),
            }
            continue

        price, measured_epoch = historical
        try:
            entry = strict_float(item.get("entry_price"), "shadow.entry_price")
        except ValueError:
            measurements[horizon] = {
                "status": "missed",
                "target_hours": target_hours,
                "reason": "invalid_entry_price",
                "recorded": timestamp(),
            }
            continue
        if entry <= 0 or price <= 0:
            measurements[horizon] = {
                "status": "missed",
                "target_hours": target_hours,
                "reason": "invalid_historical_price",
                "recorded": timestamp(),
            }
            continue

        gross_change = (price - entry) / entry * 100
        net_change = (
            price * exit_proceeds_factor
            / (entry * entry_cost_factor) - 1
        ) * 100
        actual_elapsed_hours = max(
            0.0, measured_epoch - created_epoch
        ) / 3600
        measurements[horizon] = {
            "status": "measured",
            "price": price,
            "change_percent": gross_change,
            "net_change_percent": net_change,
            "estimated_round_trip_cost_percent": round_trip_cost,
            "target_hours": target_hours,
            "actual_elapsed_hours": actual_elapsed_hours,
            "delay_minutes": abs(measured_epoch - target_epoch) / 60,
            "measurement_source": "historical_1m_kline",
            "measured": timestamp(),
            "measured_epoch": measured_epoch,
        }


def shadow_statistics(state):
    items = state.get("shadow", []) if isinstance(state, dict) else []
    if not isinstance(items, list):
        items = []

    def measurement_return(measurement):
        if not isinstance(measurement, dict):
            return None
        status = measurement.get("status")
        if status == "measured":
            # Yeni kayitlarda yalnizca komisyon/kayma sonrasi net getiri
            # performans ornegidir; brut degisimle sessizce doldurma yapma.
            if "net_change_percent" not in measurement:
                return None
            raw_value = measurement.get("net_change_percent")
        elif status is None:
            # Eski kayitlarda net alan varsa onu, yoksa tarihsel brut
            # degisimi kullan; bool ve sonlu olmayan degerleri reddet.
            raw_value = measurement.get(
                "net_change_percent",
                measurement.get("change_percent")
            )
        else:
            return None

        if isinstance(raw_value, bool):
            return None
        try:
            value = float(raw_value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(value) or value <= -100.0:
            return None
        return value

    def summarize(values, pending, missed, invalid=0):
        ordered = sorted(values)
        count = len(ordered)
        wins = sum(1 for value in ordered if value > 0)
        losses = [value for value in ordered if value < 0]
        gains = [value for value in ordered if value > 0]
        median = None
        if count:
            middle = count // 2
            median = (
                ordered[middle]
                if count % 2
                else ordered[middle - 1] / 2 + ordered[middle] / 2
            )
        win_rate = wins / count if count else None
        if count:
            # Wilson %95 araligi: kucuk orneklemlerde basari oraninin
            # belirsizligini gorunur kil; bu karlilik garantisi degildir.
            z = 1.96
            denominator = 1 + z * z / count
            center = (win_rate + z * z / (2 * count)) / denominator
            margin = (
                z * math.sqrt(
                    win_rate * (1 - win_rate) / count
                    + z * z / (4 * count * count)
                ) / denominator
            )
            win_rate_ci_95 = [
                max(0.0, (center - margin) * 100),
                min(100.0, (center + margin) * 100),
            ]
        else:
            win_rate_ci_95 = None

        sample_strength = (
            "kesifsel" if count < 30
            else "sinirli" if count < 100
            else "daha genis, yine de kesin degil"
        )

        # Degerleri once orneklem sayisina bolmek, sonlu ama cok buyuk
        # girdilerde ortalama toplaminin tasmasini engeller.
        average = math.fsum(value / count for value in ordered) if count else None

        profit_factor = None
        if losses and gains:
            gain_scale = max(gains)
            loss_scale = max(abs(value) for value in losses)
            scaled_gains = math.fsum(value / gain_scale for value in gains)
            scaled_losses = math.fsum(abs(value) / loss_scale for value in losses)
            candidate = (gain_scale / loss_scale) * (scaled_gains / scaled_losses)
            if math.isfinite(candidate):
                profit_factor = candidate

        return {
            "count": count,
            "pending": pending,
            "missed": missed,
            "invalid": invalid,
            "wins": wins,
            "losses": len(losses),
            "win_rate": win_rate * 100 if win_rate is not None else None,
            "win_rate_ci_95": win_rate_ci_95,
            "sample_strength": sample_strength,
            "average": average,
            "median": median,
            "profit_factor": profit_factor,
            "best": max(ordered) if count else None,
            "worst": min(ordered) if count else None,
        }

    result = {}
    for horizon in SHADOW_HORIZONS:
        values = []
        cohorts = {
            "approved": {"values": [], "pending": 0, "missed": 0, "invalid": 0},
            "rejected_near_miss": {"values": [], "pending": 0, "missed": 0, "invalid": 0},
        }
        score_bands = {}
        rejection_reasons = {}
        market_regimes = {}
        total_pending = 0
        total_missed = 0
        total_invalid = 0
        invalid_kind_records = 0

        def new_group():
            return {"values": [], "pending": 0, "missed": 0, "invalid": 0}

        for item in items:
            if not isinstance(item, dict):
                continue

            kind = item.get("kind", "approved")
            # Bozuk state'te kind list/dict gibi hashlenemeyen bir tip
            # olabilir; rapor uretimi bu kayit yuzunden durmamali.
            known_kind = isinstance(kind, str) and kind in cohorts
            if not known_kind:
                invalid_kind_records += 1
                kind = None

            band_value = item.get("score_band")
            band = (
                band_value[:32]
                if isinstance(band_value, str) and band_value.strip()
                else "Bilinmeyen"
            )
            reason_value = item.get("rejection_reason")
            if isinstance(reason_value, str) and reason_value.strip():
                reason = reason_value[:100]
            else:
                reason = (
                    "Onayli AL adayi"
                    if kind == "approved"
                    else "Bilinmeyen red nedeni"
                )
            regime = item.get("market_regime", "unknown")
            if not isinstance(regime, str) or regime not in {
                "bull_high_vol", "bull_normal_vol",
                "bear_high_vol", "bear_normal_vol",
                "sideways_high_vol", "sideways_normal_vol",
            }:
                regime = "unknown"

            band_group = score_bands.setdefault(band, new_group())
            reason_group = rejection_reasons.setdefault(reason, new_group())
            regime_group = market_regimes.setdefault(regime, new_group())

            has_measurements_field = "measurements" in item
            measurements = item.get("measurements")
            malformed_measurements_container = (
                has_measurements_field and not isinstance(measurements, dict)
            )
            has_measurement = (
                isinstance(measurements, dict) and horizon in measurements
            )
            measurement = (
                measurements.get(horizon) if has_measurement else None
            )
            if isinstance(measurement, dict) and measurement.get("status") == "missed":
                total_missed += 1
                band_group["missed"] += 1
                reason_group["missed"] += 1
                regime_group["missed"] += 1
                if known_kind:
                    cohorts[kind]["missed"] += 1
                continue

            value = measurement_return(measurement)
            if value is not None:
                values.append(value)
                band_group["values"].append(value)
                reason_group["values"].append(value)
                regime_group["values"].append(value)
                if known_kind:
                    cohorts[kind]["values"].append(value)
                continue

            if not has_measurement and not malformed_measurements_container:
                total_pending += 1
                band_group["pending"] += 1
                reason_group["pending"] += 1
                regime_group["pending"] += 1
                if known_kind:
                    cohorts[kind]["pending"] += 1
            else:
                # Bozuk/yarim olcum kayitlarini bekleyen veri gibi gostermek,
                # olcum kuyrugunu ve orneklem guvenini yapay olarak sisirir.
                total_invalid += 1
                band_group["invalid"] += 1
                reason_group["invalid"] += 1
                regime_group["invalid"] += 1
                if known_kind:
                    cohorts[kind]["invalid"] += 1

        result[horizon] = summarize(
            values, total_pending, total_missed, total_invalid
        )
        result[horizon]["invalid_kind_records"] = invalid_kind_records
        result[horizon]["cohorts"] = {
            kind: summarize(
                cohort["values"], cohort["pending"], cohort["missed"],
                cohort["invalid"]
            )
            for kind, cohort in cohorts.items()
        }
        result[horizon]["score_bands"] = {
            band: summarize(
                group["values"], group["pending"],
                group["missed"], group["invalid"]
            )
            for band, group in sorted(score_bands.items())
        }
        result[horizon]["rejection_reasons"] = {
            reason: summarize(
                group["values"], group["pending"],
                group["missed"], group["invalid"]
            )
            for reason, group in sorted(
                rejection_reasons.items(),
                key=lambda pair: (
                    -(len(pair[1]["values"]) + pair[1]["pending"] + pair[1]["missed"]),
                    pair[0],
                )
            )
        }
        result[horizon]["market_regimes"] = {
            regime: summarize(
                group["values"], group["pending"],
                group["missed"], group["invalid"]
            )
            for regime, group in sorted(market_regimes.items())
        }

    return result


# ============================================================
# PERFORMANS VE RED NEDENLERI
# ============================================================

def performance_statistics(state):
    raw_trades = state.get("closed_trades", []) if isinstance(state, dict) else []
    if not isinstance(raw_trades, list):
        raw_trades = []
    # Bozuk arsiv satirlari raporu dusurmesin; kayitlar state dosyasinda
    # korunur, yalnizca guvenilir sozluk kayitlari istatistige dahil edilir.
    trades = [trade for trade in raw_trades if isinstance(trade, dict)]
    invalid_trade_records = len(raw_trades) - len(trades)
    pnl_values = [safe_float(x.get("net_pnl")) for x in trades]

    by_version = {}
    for trade in trades:
        version = trade.get("strategy_version")
        if not isinstance(version, str) or not version.strip():
            version = "legacy_unversioned"
        pnl = safe_float(trade.get("net_pnl"))
        version_stats = by_version.setdefault(
            version,
            {"total": 0, "wins": 0, "losses": 0, "net": 0.0, "gross_profit": 0.0, "gross_loss": 0.0},
        )
        version_stats["total"] += 1
        version_stats["net"] += pnl
        if pnl > 0:
            version_stats["wins"] += 1
            version_stats["gross_profit"] += pnl
        elif pnl < 0:
            version_stats["losses"] += 1
            version_stats["gross_loss"] += abs(pnl)

    for version_stats in by_version.values():
        count = version_stats["total"]
        gross_loss_by_version = version_stats.pop("gross_loss")
        gross_profit_by_version = version_stats.pop("gross_profit")
        version_stats["win_rate"] = (
            version_stats["wins"] / count * 100 if count else 0.0
        )
        version_stats["profit_factor"] = (
            gross_profit_by_version / gross_loss_by_version
            if gross_loss_by_version > 0
            else None
        )
        version_stats["expectancy"] = (
            version_stats["net"] / count if count else 0.0
        )
    profits = [value for value in pnl_values if value > 0]
    losses = [value for value in pnl_values if value < 0]

    total = len(pnl_values)
    wins = len(profits)
    loss_count = len(losses)
    gross_profit = math.fsum(profits)
    gross_loss = abs(math.fsum(losses))
    average_win = math.fsum(profits) / wins if wins else None
    average_loss = math.fsum(losses) / loss_count if loss_count else None

    # Kapali islemlerin sirali gerceklesmis PnL serisinden hesaplanir.
    # Acik pozisyon ici dususleri kapsamadigi raporda acikca belirtilir.
    initial_balance = safe_float(state.get("initial_balance"))
    equity = initial_balance
    peak = initial_balance
    max_drawdown_percent = None
    if initial_balance > 0:
        max_drawdown_percent = 0.0
        for value in pnl_values:
            equity += value
            if not math.isfinite(equity):
                max_drawdown_percent = None
                break
            peak = max(peak, equity)
            if peak > 0:
                drawdown = (peak - equity) / peak * 100
                max_drawdown_percent = max(max_drawdown_percent, drawdown)

    return {
        "total": total,
        "by_version": by_version,
        "execution_warning_trades": sum(
            1
            for trade in trades
            if isinstance(trade, dict)
            and isinstance(trade.get("execution_warning"), str)
            and bool(trade.get("execution_warning").strip())
        ),
        "wins": wins,
        "losses": loss_count,
        "breakeven": total - wins - loss_count,
        "win_rate": wins / total * 100 if total else 0,
        "profit_factor": (
            gross_profit / gross_loss if gross_loss > 0 else None
        ),
        "average_win": average_win,
        "average_loss": average_loss,
        "payoff_ratio": (
            average_win / abs(average_loss)
            if average_win is not None and average_loss not in (None, 0)
            else None
        ),
        "expectancy": math.fsum(pnl_values) / total if total else 0.0,
        "max_closed_trade_drawdown_percent": max_drawdown_percent,
        "net": state["realized_pnl_total"],
        "average": math.fsum(pnl_values) / total if total else 0.0,
    }

def legacy_accounting_audit(state):
    """Eski donem farkinin ilk kayitli mutabakat noktasini aciklar."""
    baseline = state.get("accounting_baseline")
    stored_adjustment = safe_float(
        state.get("legacy_accounting_adjustment")
    )

    if not isinstance(baseline, dict):
        return {
            "available": False,
            "stored_adjustment": stored_adjustment,
        }

    baseline_cash = safe_float(baseline.get("cash"))
    baseline_realized = safe_float(
        baseline.get("closed_trade_result")
    )
    initial = safe_float(state.get("initial_balance"))
    derived_adjustment = baseline_cash - initial - baseline_realized

    return {
        "available": True,
        "created": baseline.get("created"),
        "closed_trade_count": int(
            safe_float(baseline.get("closed_trade_count"))
        ),
        "cash": baseline_cash,
        "closed_trade_result": baseline_realized,
        "derived_adjustment": derived_adjustment,
        "stored_adjustment": stored_adjustment,
        "difference": stored_adjustment - derived_adjustment,
    }


def count_rejections(results):
    counts = {}

    for item in results:
        if item["approved"]:
            continue

        reason = item.get("reason", "Bilinmiyor")
        counts[reason] = counts.get(reason, 0) + 1

    return sorted(
        counts.items(),
        key=lambda x: x[1],
        reverse=True
    )


def excluded_open_position_symbols(state):
    """Report legacy holdings excluded from the current crypto-only buy universe."""
    positions = state.get("positions", {}) if isinstance(state, dict) else {}
    if not isinstance(positions, dict):
        return []

    excluded = []
    for key, position in positions.items():
        raw_symbol = (
            position.get("symbol")
            if isinstance(position, dict) and isinstance(position.get("symbol"), str)
            else key
        )
        if not isinstance(raw_symbol, str):
            continue
        symbol = raw_symbol.strip().upper()
        if not symbol.endswith("USDT") or len(symbol) <= 4:
            continue
        base = symbol[:-4]
        is_excluded = (
            base in EXCLUDED_BASES
            or any(base.endswith(suffix) for suffix in EXCLUDED_SUFFIXES)
            or (
                base.endswith("B")
                and base not in CRYPTO_BASES_ENDING_B
            )
        )
        if is_excluded:
            excluded.append(symbol)

    return sorted(set(excluded))


# ============================================================
# RAPOR
# ============================================================

def shadow_confidence_interval_text(stats):
    """Format Wilson 95% bounds while rejecting malformed values."""
    interval = stats.get("win_rate_ci_95") if isinstance(stats, dict) else None
    if not isinstance(interval, list) or len(interval) != 2:
        return "hesaplanamadi"
    lower, upper = interval
    if (
        isinstance(lower, bool) or isinstance(upper, bool)
        or not isinstance(lower, (int, float))
        or not isinstance(upper, (int, float))
        or not math.isfinite(lower) or not math.isfinite(upper)
        or not 0 <= lower <= upper <= 100
    ):
        return "hesaplanamadi"
    return f"%{lower:.1f}-%{upper:.1f}"

def shadow_sample_label(count):
    """Golge performans kohortlarinin orneklem gucunu acikca etiketle."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return "gecersiz"
    if count < 30:
        return "kesifsel"
    if count < 100:
        return "sinirli"
    return "daha genis, yine de kesin degil"


def build_report(
    state,
    results,
    errors,
    snapshot,
    reconciliation,
    daily_change,
    shadow_stats,
    management_allowed,
    usdttry,
    opened,
):
    performance = performance_statistics(state)

    approved = sum(1 for x in results if x["approved"])

    lines = [
        f"MASA TARAYICI {VERSION}",
        f"Saat: {now_utc().strftime('%Y-%m-%d %H:%M UTC')}",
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
        f"Birlesik AL adayi: {approved}",
        f"Bu taramada acilan sanal pozisyon: {opened}",
        f"Acik sanal pozisyon: {len(state['positions'])}",
        "-" * 40,
        "SANAL PORTFOY - TL",
        f"Baslangic: {state['initial_balance']:.2f} TL",
        f"Nakit: {snapshot['cash']:.2f} TL",
        f"Acik pozisyon maliyeti: {snapshot['cost_basis']:.2f} TL",
        f"Acik pozisyon piyasa degeri: {snapshot['market_value']:.2f} TL",
        f"Toplam deger: {snapshot['equity']:.2f} TL",
        (
            "Toplam sonuc: "
            f"{snapshot['equity'] - state['initial_balance']:+.2f} TL"
        ),
        f"Gunluk degisim: %{daily_change:+.2f}",
        (
            "Gunluk zarar kilidi: "
            + ("AKTIF" if state["daily"]["locked"] else "PASIF")
        ),
        (
            "Pozisyon yonetimi: "
            + ("ACIK" if management_allowed else "DURDURULDU")
        ),
        "-" * 40,
        "PORTFOY MUTABAKATI",
        f"Kapanan islemler net sonucu: {state['realized_pnl_total']:+.2f} TL",
        (
            "Eski donem aciklanamayan fark: "
            f"{safe_float(state.get('legacy_accounting_adjustment')):+.4f} TL"
        ),
        (
            "Not: Toplam sonuc eski donem farkini da icerir; "
            "islem performansindan ayri degerlendirilmelidir."
        ),
        (
            "Acik pozisyon gerceklesmemis sonucu: "
            f"{snapshot['unrealized']:+.2f} TL"
        ),
        f"Beklenen portfoy degeri: {reconciliation['expected']:.2f} TL",
        f"Gercek portfoy degeri: {reconciliation['actual']:.2f} TL",
        f"Aciklanamayan fark: {reconciliation['difference']:+.4f} TL",
        (
            "Nakit + maliyet mutabakat farki: "
            f"{reconciliation['accounting_difference']:+.4f} TL"
        ),
        (
            "Mutabakat: "
            + (
                "BASARILI"
                if reconciliation["ok"]
                else "HATALI - ISLEMLER GUVENLIK NEDENIYLE DURDURULDU"
            )
        ),
        "-" * 40,
        "MIKTAR KONTROLU",
        "Otomatik coin miktari duzeltmesi kapali.",
        "Mevcut pozisyon miktarlari korunuyor.",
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
        (
            "Kar faktoru: "
            + (
                f"{performance['profit_factor']:.3f}"
                if performance["profit_factor"] is not None
                else (
                    "zararli islem yok"
                    if performance["wins"] > 0
                    else "veri yok"
                )
            )
        ),
        f"Ortalama kazanan: {performance['average_win']:+.4f} TL" if performance["average_win"] is not None else "Ortalama kazanan: veri yok",
        f"Ortalama kaybeden: {performance['average_loss']:+.4f} TL" if performance["average_loss"] is not None else "Ortalama kaybeden: veri yok",
        f"Getiri/zarar orani: {performance['payoff_ratio']:.2f}" if performance["payoff_ratio"] is not None else "Getiri/zarar orani: veri yok",
        f"Beklenen sonuc/islem: {performance['expectancy']:+.4f} TL",
        (
            "Maks. kapanis bazli dusus: "
            + (
                f"%{performance['max_closed_trade_drawdown_percent']:.2f}"
                if performance["max_closed_trade_drawdown_percent"] is not None
                else "hesaplanamadi"
            )
        ),
        "Not: Kapanis bazli dusus, acik pozisyon ici dususu kapsamaz.",
        f"Islem basina sonuc: {performance['average']:+.4f} TL",
        f"Toplam gerceklesmis sonuc: {performance['net']:+.2f} TL",
        f"Mum verisi uyarili kapanan islem: {performance['execution_warning_trades']}",
        (
            f"Strateji {STRATEGY_VERSION} kohortu: henuz kapanmis islem yok."
            if not performance["by_version"].get(STRATEGY_VERSION)
            else (
                f"Strateji {STRATEGY_VERSION} kohortu: "
                f"{performance['by_version'][STRATEGY_VERSION]['total']} kapanan | "
                f"basari %{performance['by_version'][STRATEGY_VERSION]['win_rate']:.1f} | "
                f"PF {performance['by_version'][STRATEGY_VERSION]['profit_factor'] if performance['by_version'][STRATEGY_VERSION]['profit_factor'] is not None else '-'} | "
                f"beklenti {performance['by_version'][STRATEGY_VERSION]['expectancy']:+.3f} TL/islem | "
                f"net {performance['by_version'][STRATEGY_VERSION]['net']:+.2f} TL"
            )
        ),
        (
            "Versiyonu kaydedilmemis gecmis islemler: "
            f"{performance['by_version'].get('legacy_unversioned', {}).get('total', 0)} | "
            f"net {performance['by_version'].get('legacy_unversioned', {}).get('net', 0.0):+.2f} TL"
        ),
        "-" * 40,
        "ACIK POZISYONLAR",
    ]

    if not snapshot["details"]:
        lines.append("Acik pozisyon yok.")

    for item in snapshot["details"]:
        entry = item["entry_price"]
        change = (item["price"] - entry) / entry * 100

        warning = ""

        if not item["price_safe"]:
            warning = " | FIYAT ANOMALISI - KAPATMA YOK"

        lines.append(
            f"{item['symbol']}: "
            f"giris {entry:.8f} USDT | "
            f"son {item['price']:.8f} USDT | "
            f"degisim %{change:+.2f} | "
            f"maliyet {item['cost']:.2f} TL | "
            f"deger {item['value']:.2f} TL"
            f"{warning}"
        )

    excluded_holdings = excluded_open_position_symbols(state)
    if excluded_holdings:
        lines.extend([
            "MEVCUT POZISYON EVREN UYARISI",
            "Yeni alim evreninden dislanan mevcut/legacy pozisyon: "
            + ", ".join(excluded_holdings),
            "Bu pozisyon otomatik silinmez veya miktari duzeltilmez; "
            "mevcut cikis/risk yonetimi korunur.",
        ])

    management_warnings = [
        f"{symbol}: {position.get('management_warning')}"
        for symbol, position in state["positions"].items()
        if isinstance(position, dict) and position.get("management_warning")
    ]
    if management_warnings:
        lines.extend([
            "MUM VERISI KALITE UYARILARI",
            *management_warnings[:MAX_OPEN_POSITIONS],
            "Bu pozisyonlarda eksik mum araligi nedeniyle ara fiyat hareketleri tam dogrulanamadi.",
        ])

    legacy_audit = legacy_accounting_audit(state)
    if legacy_audit.get("available"):
        lines.extend([
            "ESKI DONEM FARKININ ILK KAYITLI DENETIMI",
            f"Denetim tarihi: {legacy_audit.get('created') or 'bilinmiyor'}",
            f"O tarihteki nakit: {legacy_audit['cash']:.4f} TL",
            (
                "O tarihe kadar kapanan eski islem sonucu: "
                f"{legacy_audit['closed_trade_result']:+.4f} TL "
                f"({legacy_audit['closed_trade_count']} kayit)"
            ),
            (
                "Hesaplanan eski donem farki: "
                f"{legacy_audit['derived_adjustment']:+.4f} TL"
            ),
            (
                "Kayitli fark ile hesap arasindaki fark: "
                f"{legacy_audit['difference']:+.6f} TL"
            ),
            (
                "Bu denetim noktasi farkin nerede gorundugunu gosterir; "
                "onceki hareketlerin nedenini tek basina kanitlamaz."
            ),
        ])

    lines.extend([
        "-" * 40,
        "GOLGE SINYAL TAKIBI (KOMISYON + KAYMA SONRASI)",
    ])

    def shadow_percent(value):
        return f"%{value:.1f}" if value is not None else "veri yok"

    def shadow_average(value):
        return f"{value:+.2f}%" if value is not None else "veri yok"

    for horizon, stats in shadow_stats.items():
        pf = (
            f"{stats['profit_factor']:.2f}"
            if stats["profit_factor"] is not None
            else (
                "zarar ornegi yok"
                if stats["count"] and stats["wins"] == stats["count"]
                else "veri yok"
            )
        )
        lines.append(
            f"{horizon}: {stats['count']} olcum ({stats['sample_strength']}) | "
            f"Net basari %95 aralik: {shadow_confidence_interval_text(stats)} | "
            f"Bekleyen: {stats['pending']} | Kacirilan: {stats['missed']} | "
            f"Gecersiz olcum: {stats['invalid']} | "
            f"Basari {shadow_percent(stats['win_rate'])} | "
            f"Net ortalama {shadow_average(stats['average'])} | "
            f"Medyan {shadow_average(stats['median'])} | Kar faktoru {pf}"
        )
        if stats.get("market_regimes"):
            lines.append("  BTC PIYASA REJIMI (net ortalama / ornek):")
            for regime, group in stats["market_regimes"].items():
                lines.append(
                    f"    {regime}: {shadow_average(group['average'])} / "
                    f"{group['count']} ({shadow_sample_label(group['count'])}; "
                    f"basari {shadow_percent(group['win_rate'])})"
                )
        if stats["score_bands"]:
            lines.append("  PUAN ARALIGI (net ortalama / ornek):")
            for band, group in stats["score_bands"].items():
                lines.append(
                    f"    {band}: {shadow_average(group['average'])} / "
                    f"{group['count']} ({shadow_sample_label(group['count'])})"
                )
        reason_rows = [
            (reason, group) for reason, group in stats["rejection_reasons"].items()
            if reason != "Onayli AL adayi"
        ][:3]
        if reason_rows:
            lines.append("  RED NEDENI (net ortalama / ornek):")
            for reason, group in reason_rows:
                lines.append(
                    f"    {reason[:32]}: {shadow_average(group['average'])} / "
                    f"{group['count']} ({shadow_sample_label(group['count'])})"
                )
        if stats.get("invalid_kind_records"):
            lines.append(
                f"  Gecersiz sinyal sinifi: {stats['invalid_kind_records']} kayit (kohort disi)"
            )
        for label, kind in (("Onayli", "approved"), ("Reddedilen yakin aday", "rejected_near_miss")):
            cohort = stats["cohorts"][kind]
            lines.append(
                f"  {label}: {cohort['count']} olcum ({shadow_sample_label(cohort['count'])}) | "
                f"Basari %95 aralik: {shadow_confidence_interval_text(cohort)} | "
                f"Bekleyen {cohort['pending']} | Kacirilan {cohort['missed']} | "
                f"Gecersiz {cohort['invalid']} | "
                f"Basari {shadow_percent(cohort['win_rate'])} | "
                f"Ortalama {shadow_average(cohort['average'])}"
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
            lines.append(f"{item['symbol']}: {item['reason']}")

    if snapshot["anomalies"]:
        lines.extend([
            "-" * 40,
            "FIYAT ANOMALISI UYARILARI",
        ])

        for item in snapshot["anomalies"]:
            lines.append(
                f"{item['symbol']}: {item['price_warning']}"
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


# ============================================================
# TELEGRAM
# ============================================================

def split_telegram_message(message, max_units=3900):
    """Split Telegram text by UTF-16 units without dropping whitespace."""
    if not isinstance(message, str):
        raise TypeError("Telegram mesaji metin olmali.")
    if (
        not isinstance(max_units, int)
        or isinstance(max_units, bool)
        or max_units < 1
    ):
        raise ValueError("Telegram mesaj siniri pozitif tam sayi olmali.")

    chunks = []
    start = 0
    while start < len(message):
        units = 0
        end = start
        while end < len(message):
            char_units = 2 if ord(message[end]) > 0xFFFF else 1
            if units + char_units > max_units:
                break
            units += char_units
            end += 1

        if end == len(message):
            chunks.append(message[start:end])
            break

        newline = message.rfind("\n", start + 1, end)
        if newline >= start + min(1000, max_units // 2):
            end = newline + 1

        if end == start:
            raise ValueError("Mesaj siniri tek bir Unicode karakterinden kucuk.")
        chunks.append(message[start:end])
        start = end

    return chunks


def telegram_send(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        log("Telegram ayarlari bulunamadi.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    chunks = split_telegram_message(message)

    success = True

    for chunk_index, chunk in enumerate(chunks, 1):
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
            with urllib.request.urlopen(request, timeout=25) as response:
                raw_body = response.read()

            try:
                telegram_result = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise ValueError("Telegram API gecersiz JSON cevabi verdi.") from error

            if (
                not isinstance(telegram_result, dict)
                or telegram_result.get("ok") is not True
            ):
                description = (
                    telegram_result.get("description", "Bilinmeyen API hatasi")
                    if isinstance(telegram_result, dict)
                    else "API cevabi sozluk formatinda degil"
                )
                raise RuntimeError(f"Telegram API mesaji kabul etmedi: {description}")
            message_id, sent_at = telegram_message_metadata(telegram_result)
            archive_sent_message_safely(
                "reports/crypto/telegram_messages.jsonl",
                "Masa Tarayici",
                chunk,
                message_id,
                sent_at,
                chunk_index,
                len(chunks),
            )

        except Exception as error:
            success = False
            log(f"Telegram gonderim hatasi: {error}")

    return success


# ============================================================
# ANA TARAMA
# ============================================================

def run_scan():
    if REAL_ORDERS_ENABLED:
        raise RuntimeError("Gercek emir sistemi bu surumde kapali.")

    log(f"MASA TARAYICI {VERSION} baslatildi.")

    usdttry = get_usdttry_rate()
    log(f"USDT/TRY: {usdttry:.4f}")

    state = load_state()

    # Yuklenen state, miktarlar degistirilmeden kaydedilir.
    save_state(state)

    # Ilk portfoy kontrolu.
    snapshot = portfolio_snapshot(state, usdttry)
    reconciliation = reconcile_portfolio(state, snapshot)

    # Yalnizca eski islemler aktarilmis ve acik eski donem farki
    # mutabakat denklemine dahil edilerek kontrol basariliysa kilidi ac.
    # Gunluk zarar kilidine ve pozisyon miktarlarina dokunulmaz.
    if (
        reconciliation["ok"]
        and state.get("legacy_trades_migrated", False)
        and "legacy_accounting_adjustment" in state
    ):
        state["accounting_frozen"] = False

    management_allowed = (
        reconciliation["ok"]
        and not snapshot["anomalies"]
        and not state.get("accounting_frozen", False)
    )

    if not reconciliation["ok"]:
        state["accounting_frozen"] = True
        log(
            "MUTABAKAT HATASI. "
            "Yeni islem ve pozisyon yonetimi durduruldu."
        )

    elif snapshot["anomalies"]:
        log(
            "FIYAT ANOMALISI VAR. "
            "Pozisyon yonetimi durduruldu."
        )

    else:
        log("Ilk portfoy mutabakati basarili.")

    # Yalnizca ilk kontrol basariliysa pozisyon yonet.
    if management_allowed:
        manage_positions(state, usdttry)

    save_state(state)

    # Pozisyon yonetiminden sonra tekrar degerle.
    snapshot = portfolio_snapshot(state, usdttry)
    reconciliation = reconcile_portfolio(state, snapshot)

    if not reconciliation["ok"]:
        state["accounting_frozen"] = True
        management_allowed = False

    daily_change = update_daily_state(
        state,
        snapshot["equity"]
    )

    update_shadow(state)
    shadow_stats = shadow_statistics(state)

    save_state(state)

    log("BTC piyasa rejimi belirleniyor...")
    try:
        btc_market_regime = classify_btc_market_regime(
            get_klines("BTCUSDT", "4h", 100)
        )
    except Exception as error:
        # Rejim verisi yalnizca analiz etiketi; ana taramayi durdurmaz.
        btc_market_regime = "unknown"
        log(f"BTC rejimi alinamadi; bilinmiyor olarak kaydedilecek: {error}")

    log("Binance Spot sembolleri aliniyor...")
    symbols = get_exchange_symbols()
    log(f"Taranacak sembol: {len(symbols)}")

    results = []
    errors = []

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=6
    ) as executor:

        futures = {
            executor.submit(analyze_symbol, symbol): symbol
            for symbol in symbols
        }

        for future in concurrent.futures.as_completed(futures):
            symbol = futures[future]

            try:
                result = future.result()

                if result.get("error") or result.get("reason", "").startswith((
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
                    "reason": f"{type(error).__name__}: {error}",
                })

    approved = sorted(
        [x for x in results if x["approved"]],
        key=lambda x: x["score"],
        reverse=True
    )

    opened = 0

    # Onayli sinyallerin yanında, yeterli veri taşıyan ve birleşik puanı
    # gölge eşiğini geçen reddedilmiş adaylar da izlenir. Bu katman hiçbir
    # koşulda sanal/gerçek pozisyon açmaz ve işlem filtrelerini gevşetmez.
    for signal in results:
        if signal.get("shadow_candidate") and safe_float(signal.get("price")) > 0:
            add_shadow_signal(state, signal, btc_market_regime)

    # Bu taramada eklenen adaylarin bekleyen sayilari da ayni raporda gorunsun.
    shadow_stats = shadow_statistics(state)

    # Yeni islem icin mutabakat ve fiyat kontrolu zorunlu.
    entry_block_reason = new_entry_block_reason(
        state,
        reconciliation,
        snapshot,
        management_allowed,
    )
    can_open = entry_block_reason is None

    if can_open:
        for signal in approved:
            if len(state["positions"]) >= MAX_OPEN_POSITIONS:
                break

            try:
                current = portfolio_snapshot(state, usdttry)
                check = reconcile_portfolio(state, current)

                if not check["ok"] or current["anomalies"]:
                    state["accounting_frozen"] = True
                    log("Yeni islem oncesi mutabakat bozuldu.")
                    break

                if state["daily"]["locked"]:
                    break

                if open_position(
                    state,
                    signal,
                    usdttry,
                    current["equity"]
                ):
                    opened += 1

                    # Her islemden sonra kalici kayit.
                    save_state(state)

                    # Yeni islemin muhasebesini aninda denetle.
                    after = portfolio_snapshot(state, usdttry)
                    after_check = reconcile_portfolio(state, after)

                    if not after_check["ok"]:
                        state["accounting_frozen"] = True
                        save_state(state)
                        log("Islem sonrasi mutabakat hatasi.")
                        break

            except Exception as error:
                log(
                    f"Yeni pozisyon hatasi "
                    f"{signal['symbol']}: {error}"
                )
                break

    else:
        log(f"Yeni sanal pozisyon acilmadi: {entry_block_reason}.")

    # Son rapor oncesi hesap.
    snapshot = portfolio_snapshot(state, usdttry)
    reconciliation = reconcile_portfolio(state, snapshot)

    if not reconciliation["ok"]:
        state["accounting_frozen"] = True

    daily_change = update_daily_state(
        state,
        snapshot["equity"]
    )

    shadow_stats = shadow_statistics(state)

    final_management_allowed = (
        reconciliation["ok"]
        and not snapshot["anomalies"]
        and not state.get("accounting_frozen", False)
    )

    report = build_report(
        state,
        results,
        errors,
        snapshot,
        reconciliation,
        daily_change,
        shadow_stats,
        final_management_allowed,
        usdttry,
        opened,
    )

    # Diger Telegram botlari icin ayni taramanin yapisal cikti dosyasi.
    os.makedirs("reports/crypto", exist_ok=True)
    approved_candidates = sorted(
        [x for x in results if x.get("approved")],
        key=lambda x: safe_float(x.get("score")),
        reverse=True
    )
    machine_snapshot = {
        "generated_at": timestamp(),
        "version": VERSION,
        "strategy_version": STRATEGY_VERSION,
        "usdttry": usdttry,
        "market_regime": btc_market_regime,
        "shadow_statistics": shadow_stats,
        "approved_candidates": approved_candidates,
        "analysis_count": len(results),
        "error_count": len(errors),
        "portfolio": {
            "initial_balance": state.get("initial_balance"),
            "cash": state.get("cash"),
            "positions": state.get("positions", {}),
            "closed_trades": state.get("closed_trades", [])[-30:],
            "realized_pnl_total": state.get("realized_pnl_total", 0),
            "daily": state.get("daily", {}),
            "accounting_frozen": state.get("accounting_frozen", False),
            "snapshot": snapshot,
            "daily_change_percent": daily_change,
            "performance": performance_statistics(state),
            "reconciliation": reconciliation,
            "management_allowed": final_management_allowed,
        },
    }
    temp_path = "reports/crypto/latest_scan.json.tmp"
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(machine_snapshot, file, ensure_ascii=False, indent=2)
    os.replace(temp_path, "reports/crypto/latest_scan.json")
    log("Diger botlar icin ortak tarama verisi kaydedildi.")

    print("\n" + report)

    save_report_archive(report)
    telegram_send(report)

    save_state(state)


# ============================================================
# BASLANGIC
# ============================================================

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
