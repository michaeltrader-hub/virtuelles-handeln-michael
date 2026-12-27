"""Live market data fetcher and technical indicator engine using Yahoo Finance."""

from __future__ import annotations

import concurrent.futures
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
QUOTE_TTL_SECONDS = 25.0
FX_TTL_SECONDS = 60.0

# 29 verified Yahoo Finance tickers (13 live 24/7 crypto + 8 US leveraged ETFs + 8 high-beta stocks)
WATCHLIST: list[dict[str, str]] = [
    # 24/7 Live Crypto (EUR)
    {"symbol": "BTC-EUR", "name": "Bitcoin (BTC)", "category": "crypto"},
    {"symbol": "ETH-EUR", "name": "Ethereum (ETH)", "category": "crypto"},
    {"symbol": "SOL-EUR", "name": "Solana (SOL)", "category": "crypto"},
    {"symbol": "DOGE-EUR", "name": "Dogecoin (DOGE)", "category": "crypto"},
    {"symbol": "XRP-EUR", "name": "Ripple (XRP)", "category": "crypto"},
    {"symbol": "AVAX-EUR", "name": "Avalanche (AVAX)", "category": "crypto"},
    {"symbol": "LINK-EUR", "name": "Chainlink (LINK)", "category": "crypto"},
    {"symbol": "ADA-EUR", "name": "Cardano (ADA)", "category": "crypto"},
    {"symbol": "BNB-EUR", "name": "BNB (BNB)", "category": "crypto"},
    {"symbol": "LTC-EUR", "name": "Litecoin (LTC)", "category": "crypto"},
    {"symbol": "DOT-EUR", "name": "Polkadot (DOT)", "category": "crypto"},
    {"symbol": "UNI7083-EUR", "name": "Uniswap (UNI)", "category": "crypto"},
    {"symbol": "AAVE-EUR", "name": "Aave (AAVE)", "category": "crypto"},
    # US Leveraged ETFs (USD)
    {"symbol": "TQQQ", "name": "ProShares UltraPro QQQ (3x)", "category": "leveraged_etf"},
    {"symbol": "SQQQ", "name": "ProShares UltraPro Short QQQ (-3x)", "category": "leveraged_etf"},
    {"symbol": "SOXL", "name": "Direxion Daily Semi Bull (3x)", "category": "leveraged_etf"},
    {"symbol": "SPXL", "name": "Direxion Daily S&P 500 Bull (3x)", "category": "leveraged_etf"},
    {"symbol": "NVDL", "name": "GraniteShares 2x Long NVDA", "category": "leveraged_etf"},
    {"symbol": "MSTU", "name": "T-Rex 2x Long MSTR", "category": "leveraged_etf"},
    {"symbol": "CONL", "name": "GraniteShares 2x Long COIN", "category": "leveraged_etf"},
    {"symbol": "TSLL", "name": "Direxion 2x Long TSLA", "category": "leveraged_etf"},
    # High-Beta Stocks (USD / EUR)
    {"symbol": "NVDA", "name": "NVIDIA Corp.", "category": "stock"},
    {"symbol": "TSLA", "name": "Tesla Inc.", "category": "stock"},
    {"symbol": "MSTR", "name": "Strategy / MicroStrategy", "category": "stock"},
    {"symbol": "PLTR", "name": "Palantir Technologies", "category": "stock"},
    {"symbol": "COIN", "name": "Coinbase Global", "category": "stock"},
    {"symbol": "RHM.DE", "name": "Rheinmetall AG", "category": "stock"},
    {"symbol": "SAP.DE", "name": "SAP SE", "category": "stock"},
    {"symbol": "SIE.DE", "name": "Siemens AG", "category": "stock"},
]

WATCHLIST_BY_SYMBOL: dict[str, dict[str, str]] = {item["symbol"]: item for item in WATCHLIST}

_cache_lock = threading.Lock()
_quote_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_fx_cache: dict[str, Any] = {"ts": 0.0, "rate": None}


def _http_get_json(url: str, timeout: float = 10.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def get_eurusd_rate(force_refresh: bool = False) -> float:
    """Return live EUR/USD rate (USD per 1 EUR). Falls back to last cached value on transient error."""
    now = time.time()
    with _cache_lock:
        cached_rate = _fx_cache["rate"]
        cached_ts = _fx_cache["ts"]
        if not force_refresh and cached_rate is not None and (now - cached_ts) < FX_TTL_SECONDS:
            return float(cached_rate)

    url = "https://query1.finance.yahoo.com/v8/finance/chart/EURUSD=X?interval=15m&range=1d"
    try:
        payload = _http_get_json(url, timeout=8.0)
        result = payload["chart"]["result"][0]
        rate = float(result["meta"]["regularMarketPrice"])
        if rate <= 0:
            raise ValueError(f"Ungültiger EURUSD-Kurs: {rate}")
        with _cache_lock:
            _fx_cache["rate"] = rate
            _fx_cache["ts"] = time.time()
        return rate
    except Exception:
        if cached_rate is not None:
            return float(cached_rate)
        raise


def _compute_ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    emas = [values[0]]
    for price in values[1:]:
        emas.append(price * k + emas[-1] * (1.0 - k))
    return emas


def _compute_rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _compute_atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    if len(closes) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(closes)):
        h = highs[i]
        l = lows[i]
        pc = closes[i - 1]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    if not trs:
        return 0.0
    if len(trs) < period:
        return sum(trs) / len(trs)
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def _pct_change_by_time(
    timestamps: list[int], closes: list[float], current_price: float, lookback_seconds: int, fallback_bars: int
) -> float:
    if not closes:
        return 0.0
    target_ts = timestamps[-1] - lookback_seconds
    ref_price: float | None = None
    # Find closest candle at or before target_ts
    for i in range(len(timestamps) - 1, -1, -1):
        if timestamps[i] <= target_ts:
            ref_price = closes[i]
            break
    if ref_price is None:
        idx = max(0, len(closes) - 1 - fallback_bars)
        ref_price = closes[idx]
    if ref_price <= 0:
        return 0.0
    return round(((current_price - ref_price) / ref_price) * 100.0, 2)


def _to_eur(value: float, currency: str, eurusd: float) -> float:
    cur = (currency or "EUR").upper()
    if cur == "EUR":
        return value
    if cur == "USD":
        return value / eurusd
    # Fallback for unexpected currency: return unmodified (all watchlist tickers are EUR or USD)
    return value


def _is_market_open(meta: dict[str, Any], now_ts: int) -> bool:
    if str(meta.get("instrumentType", "")).upper() == "CRYPTOCURRENCY":
        return True
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    start = reg.get("start")
    end = reg.get("end")
    if start is not None and end is not None:
        return int(start) <= now_ts <= int(end)
    return False


def _price_round(val: float) -> float:
    if abs(val) >= 100:
        return round(val, 2)
    if abs(val) >= 1:
        return round(val, 4)
    if abs(val) >= 0.01:
        return round(val, 5)
    return round(val, 8)


def fetch_asset_data(
    symbol: str,
    interval: str = "15m",
    range_: str = "5d",
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch live Yahoo Finance quote + OHLCV candles and compute technical indicators."""
    sym = symbol.upper().strip()
    cache_key = f"{sym}:{interval}:{range_}"
    now = time.time()

    with _cache_lock:
        cached = _quote_cache.get(cache_key)
        if not force_refresh and cached is not None and (now - cached[0]) < QUOTE_TTL_SECONDS:
            return dict(cached[1])

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval={interval}&range={range_}"
    try:
        payload = _http_get_json(url, timeout=10.0)
        results = payload.get("chart", {}).get("result")
        if not results:
            raise ValueError(f"Keine Daten für {sym} von Yahoo Finance erhalten.")
        res = results[0]
    except Exception:
        if cached is not None:
            return dict(cached[1])
        raise

    meta = res.get("meta") or {}
    currency = str(meta.get("currency") or "EUR").upper()
    eurusd = get_eurusd_rate(force_refresh=False) if currency != "EUR" else get_eurusd_rate(force_refresh=False)
    price_native = float(meta.get("regularMarketPrice") or 0.0)
    if price_native <= 0:
        raise ValueError(f"Ungültiger Live-Kurs für {sym}: {price_native}")

    raw_ts = res.get("timestamp") or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    raw_closes = quote.get("close") or []
    raw_highs = quote.get("high") or []
    raw_lows = quote.get("low") or []
    raw_vols = quote.get("volume") or []

    timestamps: list[int] = []
    closes_eur: list[float] = []
    highs_eur: list[float] = []
    lows_eur: list[float] = []
    vols: list[float] = []

    for i, c in enumerate(raw_closes):
        if c is None or i >= len(raw_ts):
            continue
        h = raw_highs[i] if i < len(raw_highs) and raw_highs[i] is not None else c
        l = raw_lows[i] if i < len(raw_lows) and raw_lows[i] is not None else c
        v = raw_vols[i] if i < len(raw_vols) and raw_vols[i] is not None else 0.0
        timestamps.append(int(raw_ts[i]))
        closes_eur.append(_to_eur(float(c), currency, eurusd))
        highs_eur.append(_to_eur(float(h), currency, eurusd))
        lows_eur.append(_to_eur(float(l), currency, eurusd))
        vols.append(float(v))

    price_eur = _to_eur(price_native, currency, eurusd)
    if closes_eur:
        # Ensure live price is reflected as latest point for indicator accuracy
        closes_eur_live = closes_eur[:-1] + [price_eur]
    else:
        closes_eur_live = [price_eur]
        timestamps = [int(meta.get("regularMarketTime") or now)]
        highs_eur = [price_eur]
        lows_eur = [price_eur]
        vols = [0.0]

    rsi14 = _compute_rsi(closes_eur_live, 14)
    ema9_series = _compute_ema(closes_eur_live, 9)
    ema21_series = _compute_ema(closes_eur_live, 21)
    ema9 = ema9_series[-1]
    ema21 = ema21_series[-1]
    trend = "BULLISH" if ema9 > ema21 else "BEARISH"
    ema_spread_pct = round(((ema9 - ema21) / ema21) * 100.0, 3) if ema21 > 0 else 0.0

    atr14_eur = _compute_atr(highs_eur, lows_eur, closes_eur_live, 14)
    atr14_pct = round((atr14_eur / price_eur) * 100.0, 2) if price_eur > 0 else 0.0

    chg_1h_pct = _pct_change_by_time(timestamps, closes_eur_live, price_eur, 3600, 4)
    chg_4h_pct = _pct_change_by_time(timestamps, closes_eur_live, price_eur, 4 * 3600, 16)
    chg_24h_pct = _pct_change_by_time(timestamps, closes_eur_live, price_eur, 24 * 3600, 96)
    chg_5d_pct = round(((price_eur - closes_eur_live[0]) / closes_eur_live[0]) * 100.0, 2) if closes_eur_live[0] > 0 else 0.0

    # 24h high/low window
    cutoff_24h = timestamps[-1] - 24 * 3600
    h24_candidates = [highs_eur[i] for i in range(len(timestamps)) if timestamps[i] >= cutoff_24h]
    l24_candidates = [lows_eur[i] for i in range(len(timestamps)) if timestamps[i] >= cutoff_24h]
    high_24h_eur = max(h24_candidates) if h24_candidates else max(highs_eur[-96:])
    low_24h_eur = min(l24_candidates) if l24_candidates else min(lows_eur[-96:])

    range_24h = high_24h_eur - low_24h_eur
    pos_in_24h_range = round(((price_eur - low_24h_eur) / range_24h) * 100.0, 1) if range_24h > 0 else 50.0

    # Recent volume ratio vs 20-bar baseline
    recent_vols = vols[-4:] if len(vols) >= 4 else vols
    base_vols = vols[-24:-4] if len(vols) >= 24 else vols[:-4]
    avg_recent = (sum(recent_vols) / len(recent_vols)) if recent_vols else 0.0
    avg_base = (sum(base_vols) / len(base_vols)) if base_vols else 0.0
    if avg_base > 0:
        vol_ratio = round(avg_recent / avg_base, 2)
    else:
        vol_ratio = 1.0

    # Aggressive breakout / opportunity score (0..100) combining momentum, trend, volume, and volatility
    momentum_component = min(40.0, abs(chg_24h_pct) * 4.5 + abs(chg_4h_pct) * 6.0)
    vol_component = min(25.0, atr14_pct * 8.0)
    ema_component = min(20.0, abs(ema_spread_pct) * 15.0)
    extreme_component = 15.0 if (rsi14 >= 65 or rsi14 <= 35) else (abs(rsi14 - 50.0) * 0.6)
    breakout_score = round(min(100.0, momentum_component + vol_component + ema_component + extreme_component), 1)

    meta_info = WATCHLIST_BY_SYMBOL.get(sym, {"symbol": sym, "name": sym, "category": "other"})
    market_open = _is_market_open(meta, int(now))

    data: dict[str, Any] = {
        "symbol": sym,
        "name": meta_info["name"],
        "category": meta_info["category"],
        "instrument_type": str(meta.get("instrumentType") or ""),
        "price_native": _price_round(price_native),
        "currency": currency,
        "price_eur": _price_round(price_eur),
        "eurusd": round(eurusd, 5),
        "market_open": market_open,
        "market_time": int(meta.get("regularMarketTime") or now),
        "rsi14": rsi14,
        "ema9": _price_round(ema9),
        "ema21": _price_round(ema21),
        "ema_spread_pct": ema_spread_pct,
        "trend": trend,
        "chg_1h_pct": chg_1h_pct,
        "chg_4h_pct": chg_4h_pct,
        "chg_24h_pct": chg_24h_pct,
        "chg_5d_pct": chg_5d_pct,
        "atr14_eur": _price_round(atr14_eur),
        "atr14_pct": atr14_pct,
        "vol_ratio": vol_ratio,
        "high_24h_eur": _price_round(high_24h_eur),
        "low_24h_eur": _price_round(low_24h_eur),
        "pos_in_24h_range": pos_in_24h_range,
        "breakout_score": breakout_score,
        "fetched_at": int(now),
    }

    with _cache_lock:
        _quote_cache[cache_key] = (now, data)
    return dict(data)


def scan_watchlist(only_open: bool = False, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Concurrently scan all watchlist tickers and return enriched indicator snapshots."""
    results: list[dict[str, Any]] = []
    symbols = [item["symbol"] for item in WATCHLIST]

    # Warm FX cache once before parallel scan
    try:
        get_eurusd_rate(force_refresh=force_refresh)
    except Exception:
        pass

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        future_map = {
            executor.submit(fetch_asset_data, sym, "15m", "5d", force_refresh): sym
            for sym in symbols
        }
        for future in concurrent.futures.as_completed(future_map):
            sym = future_map[future]
            try:
                item = future.result()
                if only_open and not item["market_open"]:
                    continue
                results.append(item)
            except Exception as exc:
                if not only_open:
                    meta_info = WATCHLIST_BY_SYMBOL.get(sym, {"symbol": sym, "name": sym, "category": "other"})
                    results.append(
                        {
                            "symbol": sym,
                            "name": meta_info["name"],
                            "category": meta_info["category"],
                            "market_open": False,
                            "error": str(exc),
                            "breakout_score": -1,
                        }
                    )

    # Sort: open markets first, then highest breakout_score
    results.sort(key=lambda x: (1 if x.get("market_open") else 0, float(x.get("breakout_score", 0))), reverse=True)
    return results
