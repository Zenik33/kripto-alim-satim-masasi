
import concurrent.futures
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone


# =========================================================
# MASA TARAYICI 5.6
# GELISTIRILMIS SANAL KRIPTO ISLEM SISTEMI
# GERCEK EMIR GONDERMEZ
# =========================================================

VERSION = "5.6"

BASE_URL = "https://data-api.binance.vision"
STATE_FILE = "paper_state.json"

# -------------------------
# PORTFOY VE RISK
# -------------------------

STARTING_BALANCE = 100.0

MAX_TRADE_VALUE = 20.0
MAX_POSITIONS = 5

RISK_PER_TRADE = 0.01
MAX_DAILY_LOSS = 0.03

FEE_RATE = 0.001
SLIPPAGE_RATE = 0.0005

# -------------------------
# STOP VE HEDEF
# -------------------------

ATR_STOP_MULTIPLIER = 1.5
ATR_TARGET_MULTIPLIER = 2.5

MAX_ATR_PERCENT = 0.08
MAX_STOP_PERCENT = 0.05
MAX_TARGET_PERCENT = 0.12

TRAILING_ACTIVATION = 0.05
TRAILING_DISTANCE = 0.025
BREAK_EVEN_ACTIVATION = 0.03

REENTRY_WAIT_HOURS = 6

# -------------------------
# TARAMA
# -------------------------

USDT_PAIR_COUNT = 40
TRY_PAIR_COUNT = 20

MAX_WORKERS = 8
REPORT_INTERVAL_SECONDS = 7200

# -------------------------
# SINYAL AYARLARI
# -------------------------

DAILY_BUY_SCORE_MIN = 75

WEEKLY_BUY_SCORE_MIN = 75
WEEKLY_RISK_SCORE_MIN = 45

WEEKLY_SELL_SCORE_MAX = 85
WEEKLY_EMA_TOLERANCE = 0.98

SELL_SCORE_MIN = 70

MIN_VOLUME_RATIO = 1.05
MIN_RSI = 48
MAX_RSI = 68

# -------------------------
# GERCEK EMIR GUVENLIGI
# -------------------------

REAL_ORDERS_ENABLED = False

# -------------------------
# STABLECOIN FILTRESI
# -------------------------

# USDT burada bulunur; ancak filtre sadece BASE ASSET
# icin uygulanir. BTCUSDT gibi pariteler acik kalir.

STABLECOINS = {
    "USDC",
    "USDT",
    "BUSD",
    "TUSD",
    "FDUSD",
    "USDP",
    "DAI",
    "USDE",
    "USDS",
    "PYUSD",
    "EURC",
    "USTC",
    "BFUSD",
    "USDD",
    "FRAX",
    "LUSD",
    "GUSD",
    "RLUSD",
    "USD1",
    "XUSD"
}

LEVERAGED_SUFFIXES = (
    "UP",
    "DOWN",
    "BULL",
    "BEAR"
)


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

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


def telegram(message):

    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(message)
        return False

    url = (
        f"https://api.telegram.org/bot"
        f"{TELEGRAM_TOKEN}/sendMessage"
    )

    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message[:4000]
    }).encode()

    request = urllib.request.Request(
        url,
        data=payload,
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=20
        ) as response:

            result = json.loads(
                response.read().decode()
            )

            return bool(result.get("ok"))

    except Exception as exc:
        print("Telegram gonderim hatasi:", exc)
        return False


# =========================================================
# BINANCE API
# =========================================================

def http_get(path, params=None):

    url = BASE_URL + path

    if params:
        url += "?" + urllib.parse.urlencode(params)

    error = None

    for attempt in range(3):

        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": f"MasaTarayici/{VERSION}"
                }
            )

            with urllib.request.urlopen(
                request,
                timeout=25
            ) as response:

                return json.loads(
                    response.read().decode()
                )

        except Exception as exc:
            error = exc
            time.sleep(1.5 * (attempt + 1))

    raise RuntimeError(
        f"Binance API hatasi: {error}"
    )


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
# AYNI COIN ICIN TEK YENI POZISYON
# ESKI POZISYONLARIN FIYAT TAKIBI KORUNUR
# =========================================================

def get_symbols(usdt_try, existing_symbols=None):

    existing_symbols = existing_symbols or set()

    info = http_get("/api/v3/exchangeInfo")
    tickers = http_get("/api/v3/ticker/24hr")

    allowed = {}
    trackable = {}

    for item in info.get("symbols", []):

        base = item.get("baseAsset", "")
        quote = item.get("quoteAsset", "")

        if (
            item.get("status") == "TRADING"
            and quote in ("USDT", "TRY")
            and item.get("isSpotTradingAllowed", False)
        ):
            symbol = item["symbol"]
            trackable[symbol] = item

            if (
                base not in STABLECOINS
                and not base.endswith(LEVERAGED_SUFFIXES)
            ):
                allowed[symbol] = item

    # Stablecoin veya filtre disi eski pozisyonlar yeni alim adayi
    # yapilmaz; ancak acik pozisyon fiyat takibi icin korunur.
    for symbol in existing_symbols:

        if symbol in trackable:
            allowed[symbol] = trackable[symbol]

    usdt_pairs = []
    try_pairs = []
    prices = {}

    for ticker in tickers:

        symbol = ticker.get("symbol")

        if symbol not in allowed:
            continue

        try:
            volume = float(ticker.get("quoteVolume", 0))
            price = float(ticker.get("lastPrice", 0))

        except (TypeError, ValueError):
            continue

        if volume <= 0 or price <= 0:
            continue

        prices[symbol] = price

        item = allowed[symbol]
        base = item["baseAsset"]
        quote = item["quoteAsset"]

        # Stablecoinler sadece mevcut pozisyon fiyat takibi icindir.
        if (
            base in STABLECOINS
            or base.endswith(LEVERAGED_SUFFIXES)
        ):
            continue

        # Hacim USDT cinsine cevrilerek karsilastirilir.
        volume_usdt = (
            volume
            if quote == "USDT"
            else volume / usdt_try
        )

        row = (
            symbol,
            base,
            volume_usdt
        )

        if quote == "USDT":
            usdt_pairs.append(row)
        else:
            try_pairs.append(row)

    usdt_pairs.sort(
        key=lambda x: x[2],
        reverse=True
    )

    try_pairs.sort(
        key=lambda x: x[2],
        reverse=True
    )

    selected = []
    selected_bases = set()

    # Once en likit USDT pariteleri.
    for symbol, base, volume in usdt_pairs:

        if len(selected) >= USDT_PAIR_COUNT:
            break

        if base in selected_bases:
            continue

        selected.append(symbol)
        selected_bases.add(base)

    # Ardindan daha once secilmemis TRY coinleri.
    try_count = 0

    for symbol, base, volume in try_pairs:

        if try_count >= TRY_PAIR_COUNT:
            break

        if base in selected_bases:
            continue

        selected.append(symbol)
        selected_bases.add(base)
        try_count += 1

    # Acik pozisyonlar tarama disinda kalmasin.
    # Stablecoin eski pozisyonlari da burada korunur.
    for symbol in existing_symbols:

        if symbol in allowed and symbol not in selected:
            selected.append(symbol)

    return selected, prices


def convert_prices_to_try(prices, usdt_try):

    converted = {}

    for symbol, price in prices.items():

        if symbol.endswith("USDT"):
            converted[symbol] = price * usdt_try
        else:
            converted[symbol] = price

    return converted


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

        # Sadece kapanmis mumlar.
        if candle["close_time"] < current_ms:
            result.append(candle)

    return result


# =========================================================
# TEKNIK INDIKATORLER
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

    gains = [
        max(x, 0.0)
        for x in changes
    ]

    losses = [
        max(-x, 0.0)
        for x in changes
    ]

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

    return 100.0 - 100.0 / (1.0 + rs)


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

    closes = [
        c["close"] for c in candles
    ]

    volumes = [
        c["volume"] for c in candles
    ]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)

    e12 = ema(closes, 12)
    e26 = ema(closes, 26)

    if not all((e20, e50, e12, e26)):
        return None

    macd = [
        a - b
        for a, b in zip(e12, e26)
    ]

    signal = ema(macd, 9)

    if not signal:
        return None

    current_rsi = rsi(closes)

    buy = 0

    buy += 20 if closes[-1] > e20[-1] else 0
    buy += 20 if e20[-1] > e50[-1] else 0

    buy += (
        15
        if MIN_RSI <= current_rsi <= MAX_RSI
        else 0
    )

    buy += 15 if macd[-1] > signal[-1] else 0
    buy += 10 if closes[-1] > closes[-6] else 0
    buy += 10 if e20[-1] > e20[-4] else 0

    recent_vol = sum(volumes[-5:]) / 5
    base_vol = sum(volumes[-20:-5]) / 15

    vol_ratio = (
        recent_vol / base_vol
        if base_vol > 0
        else 0
    )

    if vol_ratio >= MIN_VOLUME_RATIO:
        buy += 10

    sell = 0

    sell += 25 if closes[-1] < e20[-1] else 0
    sell += 25 if e20[-1] < e50[-1] else 0
    sell += 25 if macd[-1] < signal[-1] else 0
    sell += 25 if closes[-1] < closes[-6] else 0

    return {
        "buy_score": min(buy, 100),
        "sell_score": min(sell, 100),
        "rsi": current_rsi,
        "volume_ratio": vol_ratio,
        "atr": atr(candles),
        "close": closes[-1],
        "ema20": e20[-1],
        "ema50": e50[-1],
        "trend_up": e20[-1] > e50[-1],
        "above_ema50": closes[-1] > e50[-1]
    }


# =========================================================
# HAFTALIK RISK FILTRESI
# =========================================================

def weekly_risk_check(weekly):

    if weekly is None:
        return False, "VERI_YETERSIZ"

    if weekly["sell_score"] >= WEEKLY_SELL_SCORE_MAX:
        return False, "HAFTALIK_SAT"

    if (
        weekly["close"]
        < weekly["ema50"] * WEEKLY_EMA_TOLERANCE
    ):
        return False, "EMA50_ZAYIF"

    if weekly["buy_score"] < WEEKLY_RISK_SCORE_MIN:

        if not (
            weekly["trend_up"]
            or weekly["above_ema50"]
        ):
            return False, "HAFTALIK_TREND_ZAYIF"

    return True, "GECTI"


# =========================================================
# PARITE ANALIZI
# =========================================================

def evaluate_symbol(symbol, raw_price, usdt_try):

    try:

        daily = get_klines(
            symbol,
            "1d",
            120
        )

        weekly = get_klines(
            symbol,
            "1w",
            120
        )

        day = analyze(daily)
        week = analyze(weekly)

        if day is None or week is None:
            return None

        conversion = (
            usdt_try
            if symbol.endswith("USDT")
            else 1.0
        )

        price_try = raw_price * conversion
        atr_try = day["atr"] * conversion

        reasons = []

        base = (
            symbol[:-4] if symbol.endswith("USDT")
            else symbol[:-3] if symbol.endswith("TRY")
            else symbol
        )

        # Stablecoinler ve kaldiracli tokenlar
        # mevcut pozisyon takibinde kalabilir ama AL adayi olamaz.
        if (
            base in STABLECOINS
            or base.endswith(LEVERAGED_SUFFIXES)
        ):
            reasons.append("STABLECOIN")

        if day["buy_score"] < DAILY_BUY_SCORE_MIN:
            reasons.append("GUNLUK_PUAN")

        if not MIN_RSI <= day["rsi"] <= MAX_RSI:
            reasons.append("RSI")

        if day["volume_ratio"] < MIN_VOLUME_RATIO:
            reasons.append("HACIM")

        if price_try <= 0 or atr_try <= 0:
            reasons.append("FIYAT_ATR")

        atr_ratio = (
            atr_try / price_try
            if price_try > 0
            else 0
        )

        # Asiri oynak paritelerde yeni alim yapma.
        if atr_ratio > MAX_ATR_PERCENT:
            reasons.append("ASIRI_OYNAKLIK")

        daily_signal = len(reasons) == 0

        weekly_ok, weekly_reason = weekly_risk_check(
            week
        )

        buy_signal = (
            daily_signal
            and weekly_ok
        )

        sell_signal = (
            day["sell_score"] >= SELL_SCORE_MIN
            or week["sell_score"] >= 80
        )

        return {
            "price": price_try,
            "atr": atr_try,
            "atr_ratio": atr_ratio,
            "daily": day,
            "weekly": week,
            "daily_signal": daily_signal,
            "daily_reasons": reasons,
            "weekly_ok": weekly_ok,
            "weekly_reason": weekly_reason,
            "buy_signal": buy_signal,
            "sell_signal": sell_signal
        }

    except Exception as exc:

        print(
            f"{symbol} analiz hatasi: {exc}"
        )

        return None


# =========================================================
# SANAL PORTFOY
# =========================================================

def new_state():

    start = now()

    return {
        "version": VERSION,
        "status": "running",
        "started": start.isoformat(),
        "cash": STARTING_BALANCE,
        "positions": {},
        "trades": [],
        "cooldowns": {},
        "daily_date": start.date().isoformat(),
        "daily_start_equity": STARTING_BALANCE,
        "last_report": start.isoformat(),
        "scan_count": 0
    }


def save_state(state):

    temp = STATE_FILE + ".tmp"

    with open(
        temp,
        "w",
        encoding="utf-8"
    ) as file:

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

    try:

        with open(
            STATE_FILE,
            "r",
            encoding="utf-8"
        ) as file:

            state = json.load(file)

        required = {
            "cash",
            "positions",
            "trades",
            "cooldowns",
            "daily_date",
            "daily_start_equity",
            "last_report",
            "scan_count"
        }

        if not required.issubset(state):
            raise ValueError(
                "Durum dosyasinda gerekli alanlar eksik."
            )

        if not isinstance(state["positions"], dict):
            raise ValueError("Pozisyon verisi gecersiz.")

        if not isinstance(state["trades"], list):
            raise ValueError("Islem gecmisi gecersiz.")

        state["version"] = VERSION
        state["status"] = "running"

        state.setdefault("started", iso_now())
        state.setdefault("cooldowns", {})
        state.setdefault("scan_count", 0)
        state.setdefault("last_report", iso_now())

        for symbol, pos in state["positions"].items():

            pos.setdefault(
                "peak_price",
                pos.get("entry", 0)
            )

            pos.setdefault(
                "last_price",
                pos.get("entry", 0)
            )

            pos.setdefault(
                "stop",
                pos.get("entry", 0) * 0.95
            )

            pos.setdefault(
                "target",
                pos.get("entry", 0) * 1.05
            )

            pos.setdefault("entry_fee", 0)
            pos.setdefault("entry_slippage", 0)

        save_state(state)

        return state

    except Exception as exc:

        telegram(
            "UYARI: Portfoy dosyasi okunamadi.\n"
            f"Hata: {exc}\n"
            "Mevcut dosya silinmedi."
        )

        raise


# =========================================================
# PORTFOY DEGERI
# =========================================================

def equity(state, current_prices):

    total = float(state["cash"])

    for symbol, pos in state["positions"].items():

        price = current_prices.get(
            symbol,
            pos.get("last_price", pos["entry"])
        )

        exit_price = price * (1 - SLIPPAGE_RATE)

        total += (
            pos["quantity"]
            * exit_price
            * (1 - FEE_RATE)
        )

    return total


# =========================================================
# GUNLUK ZARAR SINIRI
# =========================================================

def daily_loss_limit_reached(state, current_prices):

    today = now().date().isoformat()

    if state["daily_date"] != today:

        state["daily_date"] = today

        state["daily_start_equity"] = equity(
            state,
            current_prices
        )

    start = float(state["daily_start_equity"])

    if start <= 0:
        return True

    current = equity(
        state,
        current_prices
    )

    loss_ratio = (
        (start - current) / start
    )

    return loss_ratio >= MAX_DAILY_LOSS


def daily_loss_percent(state, current_prices):

    start = float(state.get("daily_start_equity", 0))

    if start <= 0:
        return 0.0

    current = equity(state, current_prices)

    return 100 * (start - current) / start


# =========================================================
# SANAL POZISYON KAPATMA
# =========================================================

def close_position(
    state,
    symbol,
    market_price,
    reason
):

    pos = state["positions"].get(symbol)

    if not pos:
        return None

    exit_price = (
        market_price * (1 - SLIPPAGE_RATE)
    )

    gross_proceeds = (
        pos["quantity"] * exit_price
    )

    exit_fee = gross_proceeds * FEE_RATE
    proceeds = gross_proceeds - exit_fee

    pnl = proceeds - pos["cost"]

    state["cash"] += proceeds

    del state["positions"][symbol]

    state["cooldowns"][symbol] = (
        now() + timedelta(
            hours=REENTRY_WAIT_HOURS
        )
    ).isoformat()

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
        "entry_slippage": pos.get(
            "entry_slippage", 0
        ),
        "exit_slippage": (
            market_price - exit_price
        ) * pos["quantity"],
        "reason": reason,
        "closed": iso_now()
    }

    state["trades"].append(trade)

    return trade


# =========================================================
# ACIK POZISYONLARI YONET
# =========================================================

def manage_positions(
    state,
    current_prices,
    market
):

    messages = []

    for symbol in list(state["positions"]):

        pos = state["positions"][symbol]

        price = current_prices.get(symbol)

        if price is None or price <= 0:

            print(
                f"{symbol}: Fiyat bulunamadi. "
                "Pozisyon korunuyor."
            )

            continue

        pos["last_price"] = price

        pos["peak_price"] = max(
            pos.get("peak_price", pos["entry"]),
            price
        )

        gain = (
            price / pos["entry"] - 1
        )

        # Komisyon ve kaymayi karsilayan basabas stop.
        if gain >= BREAK_EVEN_ACTIVATION:

            fee_entry = (
                pos["entry"]
                * (
                    1
                    + 2 * FEE_RATE
                    + 2 * SLIPPAGE_RATE
                )
            )

            pos["stop"] = max(
                pos["stop"],
                fee_entry
            )

        # Takip eden stop.
        if gain >= TRAILING_ACTIVATION:

            trail = (
                pos["peak_price"]
                * (1 - TRAILING_DISTANCE)
            )

            pos["stop"] = max(
                pos["stop"],
                trail
            )

        item = market.get(symbol, {})

        sell_signal = item.get(
            "sell_signal",
            False
        )

        reason = None

        if price <= pos["stop"]:

            reason = (
                "IZ SUREN STOP"
                if gain >= TRAILING_ACTIVATION
                else "STOP"
            )

        elif price >= pos["target"]:

            reason = "HEDEF"

        elif sell_signal:

            reason = "SAT SINYALI"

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
                    f"Komisyon ve kayma dahil."
                )

    return messages


# =========================================================
# AYNI COIN ICIN TEK POZISYON
# =========================================================

def base_asset(symbol):

    if symbol.endswith("USDT"):
        return symbol[:-4]

    if symbol.endswith("TRY"):
        return symbol[:-3]

    return symbol


def already_holding_base(state, symbol):

    wanted_base = base_asset(symbol)

    for held_symbol in state["positions"]:

        if base_asset(held_symbol) == wanted_base:
            return True

    return False


# =========================================================
# YENI SANAL POZISYON AC
# =========================================================

def open_positions(
    state,
    market,
    current_prices
):

    messages = []

    if daily_loss_limit_reached(
        state,
        current_prices
    ):
        return messages

    candidates = sorted(
        market.items(),
        key=lambda x: (
            x[1]["daily"]["buy_score"],
            x[1]["weekly"]["buy_score"],
            x[1]["daily"]["volume_ratio"]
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

        # TRY ve USDT paritelerinden ayni coin
        # ikinci kez alinamaz.
        if already_holding_base(state, symbol):
            continue

        cooldown = state["cooldowns"].get(symbol)

        if cooldown:

            cooldown_time = parse_datetime(cooldown)

            if cooldown_time and now() < cooldown_time:
                continue

        market_price = item["price"]
        atr_value = item["atr"]

        if market_price <= 0 or atr_value <= 0:
            continue

        atr_ratio = atr_value / market_price

        if atr_ratio > MAX_ATR_PERCENT:
            continue

        entry_price = (
            market_price * (1 + SLIPPAGE_RATE)
        )

        # Stop mesafesi maksimum %5 ile sinirli.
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
            entry_price <= 0
            or stop <= 0
            or stop_distance <= 0
            or target_distance <= 0
        ):
            continue

        current_equity = equity(
            state,
            current_prices
        )

        risk_budget = (
            current_equity * RISK_PER_TRADE
        )

        unit_risk = (
            stop_distance
            + entry_price * (
                2 * FEE_RATE
                + 2 * SLIPPAGE_RATE
            )
        )

        if unit_risk <= 0:
            continue

        risk_quantity = (
            risk_budget / unit_risk
        )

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

        if allocation < 1.0:
            continue

        quantity = (
            allocation
            / (
                entry_price
                * (1 + FEE_RATE)
            )
        )

        gross_cost = (
            quantity * entry_price
        )

        entry_fee = (
            gross_cost * FEE_RATE
        )

        cost = gross_cost + entry_fee

        entry_slippage = (
            entry_price - market_price
        ) * quantity

        if cost > state["cash"]:
            continue

        state["cash"] -= cost

        state["positions"][symbol] = {

            "entry": entry_price,
            "quantity": quantity,
            "cost": cost,

            "entry_fee": entry_fee,
            "entry_slippage": entry_slippage,

            "stop": stop,
            "target": target,

            "peak_price": entry_price,
            "last_price": market_price,

            "opened": iso_now()
        }

        messages.append(
            f"SANAL ALIM: {symbol}\n"
            f"Alis: {entry_price:.8f} TL\n"
            f"Tutar: {cost:.2f} TL\n"
            f"Gunluk puan: "
            f"{item['daily']['buy_score']}/100\n"
            f"Haftalik puan: "
            f"{item['weekly']['buy_score']}/100\n"
            f"Haftalik risk filtresi: GECTI\n"
            f"RSI: {item['daily']['rsi']:.1f}\n"
            f"Hacim: "
            f"{item['daily']['volume_ratio']:.2f}x\n"
            f"ATR: %{atr_ratio * 100:.2f}\n"
            f"Stop: {stop:.8f} TL\n"
            f"Hedef: {target:.8f} TL\n"
            f"Risk butcesi: {risk_budget:.2f} TL\n"
            f"Komisyon ve kayma dahil.\n"
            f"GERCEK EMIR: KAPALI"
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

        for future in concurrent.futures.as_completed(
            futures
        ):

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
# ELEME ANALIZI
# =========================================================

def rejection_report(market):

    counts = {
        "GUNLUK_PUAN": 0,
        "STABLECOIN": 0,
        "RSI": 0,
        "HACIM": 0,
        "FIYAT_ATR": 0,
        "ASIRI_OYNAKLIK": 0,
        "HAFTALIK_SAT": 0,
        "EMA50_ZAYIF": 0,
        "HAFTALIK_TREND_ZAYIF": 0,
        "VERI_YETERSIZ": 0
    }

    for item in market.values():

        for reason in item.get(
            "daily_reasons",
            []
        ):

            if reason in counts:
                counts[reason] += 1

        if item["daily_signal"] and not item["weekly_ok"]:

            reason = item.get("weekly_reason")

            if reason in counts:
                counts[reason] += 1

    return counts


# =========================================================
# KOMISYON HESABI
# =========================================================

def commission_summary(state):

    total = 0.0
    estimated_count = 0

    for trade in state["trades"]:

        entry_fee = trade.get("entry_fee")
        exit_fee = trade.get("exit_fee")

        if entry_fee is None:

            cost = float(
                trade.get("cost", 0)
            )

            entry_fee = (
                cost * FEE_RATE / (1 + FEE_RATE)
            )

            estimated_count += 1

        if exit_fee is None:

            quantity = float(
                trade.get("quantity", 0)
            )

            exit_price = float(
                trade.get("exit", 0)
            )

            exit_fee = (
                quantity * exit_price * FEE_RATE
            )

            estimated_count += 1

        total += float(entry_fee) + float(exit_fee)

    open_fees = sum(
        float(pos.get("entry_fee", 0))
        for pos in state["positions"].values()
    )

    total += open_fees

    return total, estimated_count


# =========================================================
# ESKI POZISYON KONTROLU
# =========================================================

def legacy_position_warnings(state):
    """Eski/tekrarlanan pozisyonlari silmeden raporlar."""

    groups = {}

    for symbol in state.get("positions", {}):
        groups.setdefault(base_asset(symbol), []).append(symbol)

    duplicate_groups = [
        symbols for symbols in groups.values()
        if len(symbols) > 1
    ]

    stable_positions = [
        symbol for symbol in state.get("positions", {})
        if base_asset(symbol) in STABLECOINS
    ]

    warnings = []

    for symbols in duplicate_groups:
        warnings.append(
            "AYNI COIN CIFT KAYIT: " + " / ".join(sorted(symbols))
        )

    if stable_positions:
        warnings.append(
            "STABLECOIN ESKI POZISYON (yeni alim kapali): "
            + ", ".join(sorted(stable_positions))
        )

    return warnings


# =========================================================
# RAPOR
# =========================================================

def report(
    state,
    symbols,
    market,
    current_prices
):

    value = equity(
        state,
        current_prices
    )

    trades = state["trades"]

    wins = sum(
        trade["pnl"] > 0
        for trade in trades
    )

    losses = sum(
        trade["pnl"] < 0
        for trade in trades
    )

    rate = (
        100 * wins / len(trades)
        if trades else 0
    )

    daily = sum(
        item["daily_signal"]
        for item in market.values()
    )

    weekly_strong = sum(
        item["weekly"]["buy_score"]
        >= WEEKLY_BUY_SCORE_MIN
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

    unrealized = 0.0
    position_lines = []

    for symbol, pos in state["positions"].items():

        price = current_prices.get(
            symbol,
            pos.get("last_price", pos["entry"])
        )

        exit_price = (
            price * (1 - SLIPPAGE_RATE)
        )

        current_value = (
            pos["quantity"]
            * exit_price
            * (1 - FEE_RATE)
        )

        pnl = current_value - pos["cost"]

        unrealized += pnl

        percent = (
            100 * pnl / pos["cost"]
            if pos["cost"] else 0
        )

        position_lines.append(
            f"{symbol}: {pnl:+.2f} TL "
            f"(%{percent:+.2f}) | "
            f"Fiyat: {price:.8f} TL | "
            f"Stop: {pos['stop']:.8f}"
        )

    positions_text = (
        "\n".join(position_lines)
        if position_lines
        else "Acik pozisyon yok."
    )

    legacy_warnings = legacy_position_warnings(state)

    legacy_text = (
        "\n".join(legacy_warnings)
        if legacy_warnings
        else "Eski/tekrarlanan pozisyon uyarisi yok."
    )

    fees, estimated_count = commission_summary(
        state
    )

    rejected = rejection_report(market)

    rejection_text = (
        f"Gunluk puan: {rejected['GUNLUK_PUAN']}\n"
        f"Stablecoin filtresi: {rejected['STABLECOIN']}\n"
        f"RSI: {rejected['RSI']}\n"
        f"Hacim: {rejected['HACIM']}\n"
        f"Fiyat/ATR: {rejected['FIYAT_ATR']}\n"
        f"Asiri oynaklik: {rejected['ASIRI_OYNAKLIK']}\n"
        f"Haftalik SAT: {rejected['HAFTALIK_SAT']}\n"
        f"EMA50 zayif: {rejected['EMA50_ZAYIF']}\n"
        f"Haftalik trend: "
        f"{rejected['HAFTALIK_TREND_ZAYIF']}"
    )

    loss_limit = daily_loss_limit_reached(
        state,
        current_prices
    )

    loss_percent = daily_loss_percent(
        state,
        current_prices
    )

    risk_status = (
        "YENI ALIM DURDURULDU"
        if loss_limit
        else "AKTIF"
    )

    return (
        f"MASA TARAYICI {VERSION} RAPORU\n"
        f"Saat: {now().strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"Taranan: {len(symbols)} | "
        f"Analiz edilen: {len(market)}\n"
        "------------------------\n"
        f"Gunluk AL adayi: {daily}\n"
        f"Haftalik guclu aday (75+): {weekly_strong}\n"
        f"Haftalik risk onayi: {weekly_approved}\n"
        f"Birlesik AL sinyali: {combined}\n"
        "------------------------\n"
        f"Sanal nakit: {state['cash']:.2f} TL\n"
        f"Portfoy: {value:.2f} TL\n"
        f"Toplam K/Z: "
        f"{value - STARTING_BALANCE:+.2f} TL\n"
        f"Acik pozisyon K/Z: "
        f"{unrealized:+.2f} TL\n"
        f"Hesaplanan toplam komisyon: "
        f"{fees:.4f} TL\n"
        f"Eski kayit tahmini: {estimated_count}\n"
        "------------------------\n"
        f"GUNLUK ZARAR: %{loss_percent:.2f}\n"
        f"GUNLUK RISK DURUMU: {risk_status}\n"
        "------------------------\n"
        "ADAY ELEME ANALIZI:\n"
        f"{rejection_text}\n"
        "------------------------\n"
        f"Kapanan islem: {len(trades)}\n"
        f"Kazanan: {wins} | Kaybeden: {losses}\n"
        f"Kazanma orani: %{rate:.1f}\n"
        f"Acik pozisyon: "
        f"{len(state['positions'])}\n"
        "------------------------\n"
        "ESKI POZISYON KONTROLU:\n"
        f"{legacy_text}\n"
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
            "Guvenlik: Gercek emir sistemi desteklenmiyor."
        )

    state = load_state()

    try:

        existing_symbols = set(
            state["positions"].keys()
        )

        symbols, market, current_prices = scan(
            existing_symbols
        )

        state["scan_count"] = (
            int(state.get("scan_count", 0)) + 1
        )

        state["status"] = "running"

        # Once mevcut pozisyonlari yonet.
        for message in manage_positions(
            state,
            current_prices,
            market
        ):

            telegram(message)

        # Sonra yeni sanal pozisyonlari ac.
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

        last_report = parse_datetime(
            state["last_report"]
        )

        if last_report is None:
            last_report = now()

        if (
            now() - last_report
            >= timedelta(
                seconds=REPORT_INTERVAL_SECONDS
            )
        ):

            telegram(text_report)

            state["last_report"] = iso_now()

        print(text_report)

        save_state(state)

    except Exception as exc:

        message = (
            f"MASA TARAYICI {VERSION} HATASI\n"
            f"{type(exc).__name__}: {exc}"
        )

        print(message)

        telegram(message)

        save_state(state)

        raise


if __name__ == "__main__":
    main()
