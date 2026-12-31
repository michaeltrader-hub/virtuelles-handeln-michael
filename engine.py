"""Aggressive Paper-Trading Portfolio Engine with live pricing, isolated margin, and German journal."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

import market_data

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PORTFOLIO_FILE = DATA_DIR / "portfolio.json"
EQUITY_HISTORY_FILE = DATA_DIR / "equity_history.json"
JOURNAL_FILE = BASE_DIR / "TRADETAGEBUCH.md"

TAKER_FEE_RATE = 0.001  # 0.10% per side
MIN_FEE_EUR = 0.50
COOLDOWN_MINUTES = 180
STARTING_CAPITAL_EUR = 25000.0
MAX_EQUITY_POINTS = 1000

_lock = threading.RLock()


def _now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _now_iso() -> str:
    return _now_local().isoformat(timespec="seconds")


def _fmt_dt_de(iso_str: str) -> str:
    try:
        parsed = dt.datetime.fromisoformat(iso_str)
        return parsed.strftime("%d.%m.%Y %H:%M:%S")
    except Exception:
        return iso_str


def _fmt_eur(val: float) -> str:
    s = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def _fmt_price(val: float) -> str:
    if abs(val) >= 100:
        return _fmt_eur(val)
    if abs(val) >= 1:
        s = f"{val:,.4f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"{s} €"
    if abs(val) >= 0.01:
        s = f"{val:,.5f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"{s} €"
    s = f"{val:,.8f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def _price_round(val: float) -> float:
    if abs(val) >= 100:
        return round(val, 2)
    if abs(val) >= 1:
        return round(val, 4)
    if abs(val) >= 0.01:
        return round(val, 5)
    return round(val, 8)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _append_journal(markdown_block: str) -> None:
    JOURNAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with JOURNAL_FILE.open("a", encoding="utf-8") as f:
        f.write(markdown_block)


def _build_trade_glossary_lines(
    side: str,
    leverage: float,
    margin_eur: float,
    notional_eur: float,
    entry_price: float,
    sl_val: float | None,
    tp_val: float | None,
    liq_price: float,
    trailing_stop_pct: float | None,
    indicators: dict[str, Any],
) -> list[str]:
    """Generate concrete, plain-German explanations for every financial term in a trade."""
    lines: list[str] = []
    if side == "LONG":
        lines.append(
            f"  - **LONG:** Du setzt auf **steigende Kurse**. Steigt der Kurs über {_fmt_price(entry_price)}, machst du Gewinn; fällt er darunter, entsteht Verlust."
        )
    else:
        lines.append(
            f"  - **SHORT:** Du setzt auf **fallende Kurse**. Fällt der Kurs unter {_fmt_price(entry_price)}, machst du Gewinn; steigt er darüber, entsteht Verlust."
        )

    lines.append(
        f"  - **Hebel ({leverage:g}x) / Margin / Positionswert:** Du setzt selbst **{_fmt_eur(margin_eur)} Sicherheit (Margin)** ein. Durch den **{leverage:g}x Hebel** bewegst du aber **{_fmt_eur(notional_eur)} Positionswert (Exposure)**. Gewinne und Verluste wirken {leverage:g}-mal stärker."
    )
    if sl_val:
        lines.append(
            f"  - **Stop-Loss ({_fmt_price(sl_val)}):** Deine automatische **Notbremse**. Erreicht der Kurs diese Marke, wird der Trade sofort verkauft, um größere Verluste zu verhindern."
        )
    if tp_val:
        lines.append(
            f"  - **Take-Profit ({_fmt_price(tp_val)}):** Dein automatisches **Gewinnziel**. Dort wird der Gewinn automatisch mitgenommen."
        )
    if sl_val and tp_val:
        risk = abs(entry_price - sl_val)
        reward = abs(tp_val - entry_price)
        if risk > 0:
            crv = reward / risk
            lines.append(
                f"  - **CRV (1 : {crv:.2f}):** **Chance-Risiko-Verhältnis**. Für jeden 1 € mögliches Risiko stehen hier **{crv:.2f} € möglicher Gewinn** gegenüber (ab 1 : 2 gilt als stark)."
            )
    if trailing_stop_pct:
        lines.append(
            f"  - **Trailing-Stop ({trailing_stop_pct:.1f} %):** Ein **mitlaufender Stop-Loss**. Läuft der Trade ins Plus, zieht diese Sicherheitsmarke automatisch im Abstand von {trailing_stop_pct:.1f} % nach, um Gewinne zu sichern."
        )
    if liq_price > 0:
        lines.append(
            f"  - **Liquidation / Isolated Margin ({_fmt_price(liq_price)}):** Wenn der Kurs diese Marke trifft, ist die Margin dieses Trades ({_fmt_eur(margin_eur)}) aufgebraucht und er wird **zwangsgeschlossen**. Dein übriges Depot bleibt durch *Isolated Margin* geschützt."
        )
    else:
        lines.append(
            "  - **Liquidation (keine):** Da du ohne Hebel (1x) handelst, kann die Position nicht zwangsliquidiert werden."
        )

    rsi = indicators.get("rsi14")
    if rsi is not None:
        rsi_hint = (
            "überkauft (heißgelaufen – Rücksetzer möglich)"
            if float(rsi) >= 70
            else ("überverkauft (stark abverkauft – Erholung möglich)" if float(rsi) <= 30 else "gesunder Mittelbereich (weder extrem heiß noch kalt)")
        )
        lines.append(
            f"  - **RSI(14) = {rsi}:** Der **Relative-Stärke-Index** (Skala 0–100) misst die Kauf-/Verkaufsdynamik der letzten 14 Kerzen. Hier: *{rsi_hint}*."
        )
    ema9 = indicators.get("ema9")
    ema21 = indicators.get("ema21")
    trend = indicators.get("trend")
    if ema9 is not None and ema21 is not None:
        lines.append(
            f"  - **EMA9 / EMA21 ({trend}):** **Gleitende Durchschnitte** der letzten 9 bzw. 21 Perioden. Liegt der schnellere EMA9 ({_fmt_price(float(ema9))}) über dem EMA21 ({_fmt_price(float(ema21))}), zeigt der Trend nach oben (*BULLISH*), sonst nach unten (*BEARISH*)."
        )
    atr_pct = indicators.get("atr14_pct")
    if atr_pct is not None:
        lines.append(
            f"  - **ATR(14) = {float(atr_pct):.2f} %:** Die **Average True Range** misst, wie stark der Kurs pro 15-Minuten-Kerze im Schnitt schwankt – daran richten wir Stop-Loss und Ziel sinnvoll aus."
        )
    lines.append(
        "  - **Taker-Gebühr (0,10 %):** Realistische Handelsgebühr für den sofortigen Markt-Einstieg (und später Ausstieg), berechnet auf den gehebelten Positionswert."
    )
    return lines


def _write_initial_journal(state: dict[str, Any]) -> None:
    now_str = _fmt_dt_de(_now_iso())
    header = f"""# Virtuelles Handeln von Michael – Trade-Tagebuch (25.000 € Spielgeld-Depot)

> **Hinweis:** **100 % virtuelles Spielgeld** mit **echten Live-Börsenkursen** (Yahoo Finance). Kein Echtgeld-Konto, keine Bankdaten, keine echte Geldanlage und keine Anlageberatung.

## Kontorahmen & Strategie-Regelwerk
- **Erstellt am:** {now_str}
- **Startkapital:** {_fmt_eur(state['starting_capital_eur'])}
- **Strategie:** {state['strategy_name']}
- **Handelsuniversum:** 24/7 Krypto (BTC, ETH, SOL, DOGE, XRP, AVAX, LINK, ADA, BNB, LTC, DOT, UNI, AAVE) sowie werktags US-Hebel-ETFs (TQQQ, SQQQ, SOXL, SPXL, NVDL, MSTU, CONL, TSLL) und High-Beta-Aktien (NVDA, TSLA, MSTR, PLTR, COIN, RHM.DE, SAP.DE, SIE.DE)
- **Gebührenmodell:** Realistische **0,10 % Taker-Gebühr** pro Seite (mind. 0,50 €) auf das gehebelte Positionsvolumen (Notional)
- **Margin-Logik:** **Isolated Margin** (1x–5x Hebel, Long & Short). Jede Position ist auf ihre eigene Margin begrenzt; bei Erreichen des Liquidationskurses wird automatisch zwangsgeschlossen (kein Nachschusspflicht-Risiko)
- **Risikosteuerung:** Feste ATR-basierte Stop-Loss- und Take-Profit-Marken (CRV ≥ 2:1) sowie Trailing-Stops bei Gewinntrades
- **Tageslimit / Positionslimit:** Max. {state['max_open_positions']} parallele Positionen, max. {state['max_daily_trades']} neue Trades pro Tag, Auto-Check alle {state['auto_trade_interval_min']} Minuten

---

## Chronologisches Trade-Log

"""
    JOURNAL_FILE.write_text(header, encoding="utf-8")


def init_portfolio(force: bool = False) -> dict[str, Any]:
    """Create initial 25.000 EUR aggressive paper-trading portfolio and journal."""
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if PORTFOLIO_FILE.exists() and not force:
            return _load_json(PORTFOLIO_FILE, {})

        now_iso = _now_iso()
        state: dict[str, Any] = {
            "starting_capital_eur": STARTING_CAPITAL_EUR,
            "cash_eur": STARTING_CAPITAL_EUR,
            "strategy_name": "Aggressiv v2.0 (Schnelle Gewinnmitnahme, Break-Even +1,3 %, 0,9 % Trailing, ETF-Schutz)",
            "auto_trade_enabled": True,
            "auto_trade_interval_min": 30,
            "max_open_positions": 6,
            "max_daily_trades": 12,
            "positions": [],
            "closed_trades": [],
            "symbol_cooldowns": {},
            "next_trade_id": 1,
            "created_at": now_iso,
            "updated_at": now_iso,
            "last_auto_cycle_at": None,
        }
        _atomic_write_json(PORTFOLIO_FILE, state)
        _atomic_write_json(
            EQUITY_HISTORY_FILE,
            [
                {
                    "ts": now_iso,
                    "total_equity_eur": STARTING_CAPITAL_EUR,
                    "cash_eur": STARTING_CAPITAL_EUR,
                    "invested_margin_eur": 0.0,
                    "unrealized_pnl_eur": 0.0,
                }
            ],
        )
        _write_initial_journal(state)
        return state


def load_portfolio() -> dict[str, Any]:
    with _lock:
        if not PORTFOLIO_FILE.exists():
            return init_portfolio(force=False)
        return _load_json(PORTFOLIO_FILE, {})


def _save_portfolio(state: dict[str, Any]) -> None:
    state["updated_at"] = _now_iso()
    _atomic_write_json(PORTFOLIO_FILE, state)


def _append_equity_snapshot_locked(state: dict[str, Any], live_prices: dict[str, float] | None = None) -> dict[str, Any]:
    invested_margin = 0.0
    unrealized_gross = 0.0
    est_exit_fees = 0.0

    for pos in state["positions"]:
        sym = pos["symbol"]
        if live_prices and sym in live_prices:
            cur_price = live_prices[sym]
        else:
            try:
                cur_price = float(market_data.fetch_asset_data(sym)["price_eur"])
            except Exception:
                cur_price = float(pos["entry_price_eur"])

        margin = float(pos["margin_eur"])
        qty = float(pos["quantity"])
        entry = float(pos["entry_price_eur"])
        side = pos["side"]
        gross = (cur_price - entry) * qty if side == "LONG" else (entry - cur_price) * qty
        exit_fee = max(MIN_FEE_EUR, cur_price * qty * TAKER_FEE_RATE)
        # Isolated margin caps equity of a single position at 0
        pos_equity = max(0.0, margin + gross - exit_fee)
        invested_margin += margin
        unrealized_gross += (pos_equity - margin)
        est_exit_fees += exit_fee

    cash = float(state["cash_eur"])
    total_equity = round(cash + invested_margin + unrealized_gross, 2)
    point = {
        "ts": _now_iso(),
        "total_equity_eur": total_equity,
        "cash_eur": round(cash, 2),
        "invested_margin_eur": round(invested_margin, 2),
        "unrealized_pnl_eur": round(unrealized_gross, 2),
    }

    history: list[dict[str, Any]] = _load_json(EQUITY_HISTORY_FILE, [])
    history.append(point)
    if len(history) > MAX_EQUITY_POINTS:
        history = history[-MAX_EQUITY_POINTS:]
    _atomic_write_json(EQUITY_HISTORY_FILE, history)
    return point


def record_equity_snapshot() -> dict[str, Any]:
    with _lock:
        state = load_portfolio()
        return _append_equity_snapshot_locked(state)


def _count_trades_today(state: dict[str, Any]) -> int:
    today = _now_local().date().isoformat()
    count = 0
    for p in state["positions"]:
        if str(p.get("opened_at", "")).startswith(today):
            count += 1
    for t in state["closed_trades"]:
        if str(t.get("opened_at", "")).startswith(today):
            count += 1
    return count


def _is_on_cooldown(state: dict[str, Any], symbol: str) -> bool:
    raw = state.get("symbol_cooldowns", {}).get(symbol.upper())
    if not raw:
        return False
    try:
        until_dt = dt.datetime.fromisoformat(raw)
        if until_dt.tzinfo is None:
            until_dt = until_dt.astimezone()
        return _now_local() < until_dt
    except Exception:
        return False


def open_position(
    symbol: str,
    side: str,
    margin_eur: float,
    leverage: float,
    stop_loss_eur: float | None,
    take_profit_eur: float | None,
    rationale: str,
    strategy_tag: str = "Manuell / Aggressiv",
    trailing_stop_pct: float | None = None,
) -> dict[str, Any]:
    """Open a new leveraged LONG or SHORT isolated-margin paper trade at live market price."""
    sym = symbol.upper().strip()
    side_u = side.upper().strip()
    if side_u not in ("LONG", "SHORT"):
        raise ValueError(f"Ungültige Richtung '{side}'. Erlaubt: LONG oder SHORT.")
    leverage = float(leverage)
    if leverage < 1.0 or leverage > 5.0:
        raise ValueError(f"Ungültiger Hebel {leverage}x. Erlaubt: 1x bis 5x.")
    margin_eur = round(float(margin_eur), 2)
    if margin_eur < 100.0:
        raise ValueError(f"Mindest-Margin beträgt 100,00 € (übergeben: {margin_eur:.2f} €).")

    data = market_data.fetch_asset_data(sym, force_refresh=True)
    if not data["market_open"]:
        raise ValueError(
            f"Markt für {sym} ({data['name']}) ist aktuell GESCHLOSSEN. "
            "Keine Ausführung zu veralteten Kursen."
        )

    entry_price = float(data["price_eur"])
    notional_eur = round(margin_eur * leverage, 2)
    entry_fee_eur = round(max(MIN_FEE_EUR, notional_eur * TAKER_FEE_RATE), 2)
    quantity = notional_eur / entry_price

    # Isolated margin liquidation price (90% margin loss buffer before forced close)
    if side_u == "LONG":
        liq_price = 0.0 if leverage <= 1.0 else _price_round(entry_price * (1.0 - 0.90 / leverage))
    else:
        liq_price = _price_round(entry_price * (1.0 + 0.90 / leverage))

    # Validate SL / TP sanity relative to entry
    sl_val = _price_round(float(stop_loss_eur)) if stop_loss_eur is not None and float(stop_loss_eur) > 0 else None
    tp_val = _price_round(float(take_profit_eur)) if take_profit_eur is not None and float(take_profit_eur) > 0 else None
    if side_u == "LONG":
        if sl_val is not None and sl_val >= entry_price:
            raise ValueError(f"LONG Stop-Loss ({sl_val}) muss unter dem Einstiegskurs ({entry_price}) liegen.")
        if tp_val is not None and tp_val <= entry_price:
            raise ValueError(f"LONG Take-Profit ({tp_val}) muss über dem Einstiegskurs ({entry_price}) liegen.")
    else:
        if sl_val is not None and sl_val <= entry_price:
            raise ValueError(f"SHORT Stop-Loss ({sl_val}) muss über dem Einstiegskurs ({entry_price}) liegen.")
        if tp_val is not None and tp_val >= entry_price:
            raise ValueError(f"SHORT Take-Profit ({tp_val}) muss unter dem Einstiegskurs ({entry_price}) liegen.")

    with _lock:
        state = load_portfolio()
        total_needed = round(margin_eur + entry_fee_eur, 2)
        if float(state["cash_eur"]) < total_needed:
            raise ValueError(
                f"Nicht genug freies Cash. Benötigt: {_fmt_eur(total_needed)}, "
                f"verfügbar: {_fmt_eur(state['cash_eur'])}."
            )

        trade_id = int(state["next_trade_id"])
        state["next_trade_id"] = trade_id + 1
        state["cash_eur"] = round(float(state["cash_eur"]) - total_needed, 2)

        opened_at = _now_iso()
        position: dict[str, Any] = {
            "id": trade_id,
            "symbol": sym,
            "name": data["name"],
            "category": data["category"],
            "side": side_u,
            "status": "OPEN",
            "strategy_tag": strategy_tag,
            "opened_at": opened_at,
            "entry_price_eur": _price_round(entry_price),
            "entry_price_native": data["price_native"],
            "currency": data["currency"],
            "margin_eur": margin_eur,
            "leverage": leverage,
            "notional_eur": notional_eur,
            "quantity": quantity,
            "entry_fee_eur": entry_fee_eur,
            "stop_loss_eur": sl_val,
            "initial_stop_loss_eur": sl_val,
            "take_profit_eur": tp_val,
            "trailing_stop_pct": round(float(trailing_stop_pct), 2) if trailing_stop_pct else None,
            "peak_price_eur": _price_round(entry_price),
            "liquidation_price_eur": liq_price,
            "rationale": rationale.strip(),
            "indicators_at_entry": {
                "rsi14": data["rsi14"],
                "ema9": data["ema9"],
                "ema21": data["ema21"],
                "trend": data["trend"],
                "chg_1h_pct": data["chg_1h_pct"],
                "chg_4h_pct": data["chg_4h_pct"],
                "chg_24h_pct": data["chg_24h_pct"],
                "chg_5d_pct": data["chg_5d_pct"],
                "atr14_eur": data["atr14_eur"],
                "atr14_pct": data["atr14_pct"],
                "vol_ratio": data["vol_ratio"],
                "high_24h_eur": data["high_24h_eur"],
                "low_24h_eur": data["low_24h_eur"],
                "breakout_score": data["breakout_score"],
            },
        }
        state["positions"].append(position)
        _save_portfolio(state)

        # Compute Risk/Reward (CRV) for journal
        crv_str = "n/a"
        if sl_val and tp_val:
            risk = abs(entry_price - sl_val)
            reward = abs(tp_val - entry_price)
            if risk > 0:
                crv_str = f"1 : {reward / risk:.2f}"

        sl_text = _fmt_price(sl_val) if sl_val else "keiner"
        tp_text = _fmt_price(tp_val) if tp_val else "keiner"
        liq_text = _fmt_price(liq_price) if liq_price > 0 else "keine (1x Spot)"
        trail_text = f"{trailing_stop_pct:.1f} %" if trailing_stop_pct else "aus"

        sl_pct = ((sl_val - entry_price) / entry_price * 100.0) if sl_val else 0.0
        tp_pct = ((tp_val - entry_price) / entry_price * 100.0) if tp_val else 0.0
        side_sign = 1.0 if side_u == "LONG" else -1.0
        sl_margin_pct = sl_pct * leverage * side_sign
        tp_margin_pct = tp_pct * leverage * side_sign

        glossary_lines = _build_trade_glossary_lines(
            side=side_u,
            leverage=leverage,
            margin_eur=margin_eur,
            notional_eur=notional_eur,
            entry_price=entry_price,
            sl_val=sl_val,
            tp_val=tp_val,
            liq_price=liq_price,
            trailing_stop_pct=trailing_stop_pct,
            indicators=position["indicators_at_entry"],
        )
        glossary_block = "\n".join(glossary_lines)

        journal_block = f"""### Trade #{trade_id} [ERÖFFNET] — {side_u} {sym} ({leverage:g}x) | {strategy_tag}
- **Zeitpunkt:** {_fmt_dt_de(opened_at)}
- **Basiswert:** {data['name']} (`{sym}`)
- **Einstiegskurs (Live):** {_fmt_price(entry_price)} | **Margin:** {_fmt_eur(margin_eur)} | **Hebel:** {leverage:g}x | **Positionswert:** {_fmt_eur(notional_eur)}
- **Stückzahl:** {quantity:.6f} | **Einstiegsgebühr (0,10 %):** {_fmt_eur(entry_fee_eur)}
- **Stop-Loss:** {sl_text} ({sl_pct:+.2f} % / ca. {sl_margin_pct:+.1f} % auf Margin)
- **Take-Profit:** {tp_text} ({tp_pct:+.2f} % / ca. {tp_margin_pct:+.1f} % auf Margin) | **CRV:** {crv_str}
- **Trailing-Stop:** {trail_text} | **Liquidation (Isolated):** {liq_text}
- **Indikatoren bei Einstieg:** RSI(14) = {data['rsi14']} | Trend = {data['trend']} (EMA9: {_fmt_price(data['ema9'])} / EMA21: {_fmt_price(data['ema21'])}) | 1h: {data['chg_1h_pct']:+.2f} % | 4h: {data['chg_4h_pct']:+.2f} % | 24h: {data['chg_24h_pct']:+.2f} % | 5d: {data['chg_5d_pct']:+.2f} % | ATR(14): {data['atr14_pct']:.2f} % | Score: {data['breakout_score']}/100
- **Begründung:** {rationale.strip()}
- **Fachbegriffe in diesem Trade einfach erklärt:**
{glossary_block}
- **Rest-Cash nach Eröffnung:** {_fmt_eur(state['cash_eur'])}

"""
        _append_journal(journal_block)
        _append_equity_snapshot_locked(state, live_prices={sym: entry_price})
        return position


def _format_duration_de(start_iso: str, end_iso: str) -> str:
    try:
        s = dt.datetime.fromisoformat(start_iso)
        e = dt.datetime.fromisoformat(end_iso)
        total_sec = max(0, int((e - s).total_seconds()))
        hours, rem = divmod(total_sec, 3600)
        mins, secs = divmod(rem, 60)
        if hours > 0:
            return f"{hours}h {mins}m"
        if mins > 0:
            return f"{mins}m {secs}s"
        return f"{secs}s"
    except Exception:
        return "unbekannt"


def close_position(
    trade_id: int,
    reason: str = "Manuell geschlossen",
    closing_note: str = "",
    override_exit_price: float | None = None,
) -> dict[str, Any]:
    """Close an open position at live market price with isolated-margin protection."""
    with _lock:
        state = load_portfolio()
        idx = next((i for i, p in enumerate(state["positions"]) if int(p["id"]) == int(trade_id)), None)
        if idx is None:
            raise ValueError(f"Offene Position #{trade_id} wurde nicht gefunden.")
        pos = state["positions"][idx]
        sym = pos["symbol"]

    if override_exit_price is not None and override_exit_price > 0:
        exit_price = float(override_exit_price)
    else:
        data = market_data.fetch_asset_data(sym, force_refresh=True)
        exit_price = float(data["price_eur"])

    with _lock:
        state = load_portfolio()
        idx = next((i for i, p in enumerate(state["positions"]) if int(p["id"]) == int(trade_id)), None)
        if idx is None:
            raise ValueError(f"Offene Position #{trade_id} wurde inzwischen bereits geschlossen.")
        pos = state["positions"].pop(idx)

        entry_price = float(pos["entry_price_eur"])
        margin = float(pos["margin_eur"])
        qty = float(pos["quantity"])
        entry_fee = float(pos["entry_fee_eur"])
        side = pos["side"]
        leverage = float(pos["leverage"])

        gross_pnl = (exit_price - entry_price) * qty if side == "LONG" else (entry_price - exit_price) * qty
        exit_fee = round(max(MIN_FEE_EUR, exit_price * qty * TAKER_FEE_RATE), 2)

        # Isolated margin caps total loss at margin
        proceeds = max(0.0, round(margin + gross_pnl - exit_fee, 2))
        state["cash_eur"] = round(float(state["cash_eur"]) + proceeds, 2)

        net_pnl = round(proceeds - margin - entry_fee, 2)
        roi_margin_pct = round((net_pnl / margin) * 100.0, 2) if margin > 0 else 0.0
        move_pct = round(((exit_price - entry_price) / entry_price) * 100.0, 2)
        closed_at = _now_iso()
        duration = _format_duration_de(pos["opened_at"], closed_at)

        # Set 60-minute cooldown so bot doesn't churn the exact same coin immediately
        cooldown_until = (_now_local() + dt.timedelta(minutes=COOLDOWN_MINUTES)).isoformat(timespec="seconds")
        state.setdefault("symbol_cooldowns", {})[sym] = cooldown_until

        closed_record = dict(pos)
        closed_record.update(
            {
                "status": "CLOSED",
                "closed_at": closed_at,
                "duration": duration,
                "exit_price_eur": _price_round(exit_price),
                "exit_fee_eur": exit_fee,
                "total_fees_eur": round(entry_fee + exit_fee, 2),
                "gross_pnl_eur": round(gross_pnl, 2),
                "net_pnl_eur": net_pnl,
                "roi_margin_pct": roi_margin_pct,
                "price_move_pct": move_pct,
                "proceeds_eur": proceeds,
                "close_reason": reason,
                "closing_note": closing_note or reason,
            }
        )
        state["closed_trades"].append(closed_record)
        _save_portfolio(state)

        outcome = "GEWINN" if net_pnl > 0 else ("VERLUST" if net_pnl < 0 else "BREAKEVEN")
        takeaway = closing_note.strip() if closing_note else (
            "Zielgerichtete Ausführung gemäß Risikomanagement. "
            + ("Momentum sauber mitgenommen und Gewinn realisiert." if net_pnl > 0 else "Verlust konsequent begrenzt, um Kapital für das nächste Setup zu schützen.")
        )

        journal_block = f"""### Trade #{trade_id} [GESCHLOSSEN — {outcome}] — {side} {sym} ({leverage:g}x)
- **Geschlossen am:** {_fmt_dt_de(closed_at)} | **Haltedauer:** {duration}
- **Einstieg → Ausstieg:** {_fmt_price(entry_price)} → {_fmt_price(exit_price)} (Kursbewegung: {move_pct:+.2f} %)
- **Brutto G/V:** {_fmt_eur(gross_pnl)} | **Gebühren gesamt:** {_fmt_eur(entry_fee + exit_fee)} (Einstieg: {_fmt_eur(entry_fee)}, Ausstieg: {_fmt_eur(exit_fee)})
- **Netto G/V:** **{_fmt_eur(net_pnl)}** (**{roi_margin_pct:+.2f} % ROI auf Margin**)
- **Grund:** {reason}
- **Fazit / Notiz:** {takeaway}
- **Fachbegriffe beim Ausstieg erklärt:**
  - **Brutto vs. Netto G/V:** *Brutto* ({_fmt_eur(gross_pnl)}) ist der reine Kursgewinn/-verlust vor Kosten. *Netto* ({_fmt_eur(net_pnl)}) ist das, was nach Abzug aller Handelsgebühren ({_fmt_eur(entry_fee + exit_fee)}) wirklich auf deinem Konto landet.
  - **ROI auf Margin ({roi_margin_pct:+.2f} %):** *Return on Investment* – zeigt, wie viele Prozent du bezogen auf dein selbst eingesetztes Kapital (Margin: {_fmt_eur(margin)}) gewonnen oder verloren hast.
  - **Cooldown ({COOLDOWN_MINUTES} Min):** Kurze Sperrzeit für `{sym}`, damit der Auto-Trader nicht sofort hektisch denselben Wert erneut handelt.
- **Cash nach Schließung:** {_fmt_eur(state['cash_eur'])}

"""
        _append_journal(journal_block)
        _append_equity_snapshot_locked(state, live_prices={sym: exit_price})
        return closed_record


def toggle_auto_trade(enabled: bool | None = None) -> dict[str, Any]:
    with _lock:
        state = load_portfolio()
        if enabled is None:
            state["auto_trade_enabled"] = not bool(state.get("auto_trade_enabled", True))
        else:
            state["auto_trade_enabled"] = bool(enabled)
        _save_portfolio(state)
        return {"auto_trade_enabled": state["auto_trade_enabled"]}


def _parse_recent_journal(max_chars: int = 12000) -> str:
    if not JOURNAL_FILE.exists():
        return ""
    text = JOURNAL_FILE.read_text(encoding="utf-8")
    if len(text) <= max_chars:
        return text
    return "... (ältere Einträge in TRADETAGEBUCH.md)\n\n" + text[-max_chars:]


def evaluate_portfolio(force_refresh: bool = False) -> dict[str, Any]:
    """Return full live evaluated portfolio state with real-time P&L for all open positions."""
    with _lock:
        state = load_portfolio()
        open_positions = [dict(p) for p in state["positions"]]
        closed_trades = [dict(t) for t in state["closed_trades"]]

    # Fetch live quotes outside lock for concurrency
    live_data: dict[str, dict[str, Any]] = {}
    for pos in open_positions:
        sym = pos["symbol"]
        if sym not in live_data:
            try:
                live_data[sym] = market_data.fetch_asset_data(sym, force_refresh=force_refresh)
            except Exception:
                pass

    enriched_positions: list[dict[str, Any]] = []
    invested_margin = 0.0
    total_notional = 0.0
    unrealized_pnl = 0.0

    for pos in open_positions:
        sym = pos["symbol"]
        q = live_data.get(sym)
        cur_price = float(q["price_eur"]) if q else float(pos["entry_price_eur"])
        market_open = bool(q["market_open"]) if q else False
        entry_price = float(pos["entry_price_eur"])
        margin = float(pos["margin_eur"])
        qty = float(pos["quantity"])
        entry_fee = float(pos["entry_fee_eur"])
        side = pos["side"]

        gross_pnl = (cur_price - entry_price) * qty if side == "LONG" else (entry_price - cur_price) * qty
        est_exit_fee = max(MIN_FEE_EUR, cur_price * qty * TAKER_FEE_RATE)
        est_proceeds = max(0.0, margin + gross_pnl - est_exit_fee)
        net_est_pnl = round(est_proceeds - margin - entry_fee, 2)
        roi_margin_pct = round((net_est_pnl / margin) * 100.0, 2) if margin > 0 else 0.0
        move_pct = round(((cur_price - entry_price) / entry_price) * 100.0, 2)

        # Position value contributing to live equity (before deducting already-paid entry fee again)
        unrealized_equity_delta = round(est_proceeds - margin, 2)

        invested_margin += margin
        total_notional += float(pos["notional_eur"])
        unrealized_pnl += unrealized_equity_delta

        ep = dict(pos)
        ep.update(
            {
                "current_price_eur": _price_round(cur_price),
                "market_open": market_open,
                "price_move_pct": move_pct,
                "gross_pnl_eur": round(gross_pnl, 2),
                "est_exit_fee_eur": round(est_exit_fee, 2),
                "net_est_pnl_eur": net_est_pnl,
                "unrealized_equity_delta_eur": unrealized_equity_delta,
                "roi_margin_pct": roi_margin_pct,
                "live_rsi14": q["rsi14"] if q else None,
                "live_trend": q["trend"] if q else None,
                "live_chg_24h_pct": q["chg_24h_pct"] if q else None,
            }
        )
        enriched_positions.append(ep)

    cash = round(float(state["cash_eur"]), 2)
    start_cap = float(state["starting_capital_eur"])
    total_equity = round(cash + invested_margin + unrealized_pnl, 2)
    total_return_eur = round(total_equity - start_cap, 2)
    total_return_pct = round((total_return_eur / start_cap) * 100.0, 2) if start_cap > 0 else 0.0

    realized_pnl = round(sum(float(t.get("net_pnl_eur", 0.0)) for t in closed_trades), 2)
    total_fees_paid = round(
        sum(float(p.get("entry_fee_eur", 0.0)) for p in open_positions)
        + sum(float(t.get("total_fees_eur", 0.0)) for t in closed_trades),
        2,
    )
    wins = sum(1 for t in closed_trades if float(t.get("net_pnl_eur", 0.0)) > 0)
    win_rate = round((wins / len(closed_trades)) * 100.0, 1) if closed_trades else 0.0

    equity_history = _load_json(EQUITY_HISTORY_FILE, [])

    return {
        "starting_capital_eur": start_cap,
        "cash_eur": cash,
        "invested_margin_eur": round(invested_margin, 2),
        "total_notional_eur": round(total_notional, 2),
        "effective_leverage": round(total_notional / total_equity, 2) if total_equity > 0 else 0.0,
        "unrealized_pnl_eur": round(unrealized_pnl, 2),
        "realized_pnl_eur": realized_pnl,
        "total_fees_paid_eur": total_fees_paid,
        "total_equity_eur": total_equity,
        "total_return_eur": total_return_eur,
        "total_return_pct": total_return_pct,
        "win_rate_pct": win_rate,
        "open_count": len(enriched_positions),
        "closed_count": len(closed_trades),
        "trades_today": _count_trades_today(state),
        "max_open_positions": state["max_open_positions"],
        "max_daily_trades": state["max_daily_trades"],
        "strategy_name": state["strategy_name"],
        "auto_trade_enabled": bool(state.get("auto_trade_enabled", True)),
        "auto_trade_interval_min": int(state.get("auto_trade_interval_min", 30)),
        "last_auto_cycle_at": state.get("last_auto_cycle_at"),
        "updated_at": _now_iso(),
        "positions": enriched_positions,
        "closed_trades": list(reversed(closed_trades)),
        "equity_history": equity_history,
        "recent_journal_entries": _parse_recent_journal(),
    }


def _compute_tiered_sl(
    side: str,
    entry: float,
    peak: float,
    current_sl: float | None,
) -> tuple[float | None, bool, str | None]:
    """Compute v2.0 tiered profit-protection stop-loss strictly tightening toward profit."""
    if entry <= 0:
        return current_sl, False, None

    peak_gain_pct = ((peak - entry) / entry * 100.0) if side == "LONG" else ((entry - peak) / entry * 100.0)
    candidate_sl: float | None = None
    tier_label: str | None = None

    if peak_gain_pct >= 3.0:
        # Tier 3: Super-tight lock (0.65% behind peak)
        candidate_sl = _price_round(peak * 0.9935 if side == "LONG" else peak * 1.0065)
        tier_label = "Trailing-Stop (Stufe 3)"
    elif peak_gain_pct >= 2.0:
        # Tier 2: Tight trailing (0.9% behind peak)
        candidate_sl = _price_round(peak * 0.991 if side == "LONG" else peak * 1.009)
        tier_label = "Trailing-Stop (Stufe 2)"
    elif peak_gain_pct >= 1.3:
        # Tier 1: Break-Even lock (+0.3% buffer covers roundtrip fees)
        candidate_sl = _price_round(entry * 1.003 if side == "LONG" else entry * 0.997)
        tier_label = "Break-Even-Stop"

    if candidate_sl is None:
        return current_sl, False, None

    if side == "LONG":
        if current_sl is None or candidate_sl > current_sl:
            return candidate_sl, True, tier_label
    else:
        if current_sl is None or candidate_sl < current_sl:
            return candidate_sl, True, tier_label

    return current_sl, False, None


def check_risk_triggers() -> list[dict[str, Any]]:
    """Enforce Liquidation, Stop-Loss, v2.0 Break-Even / tiered Trailing-Stop, and Take-Profit on live prices."""
    actions: list[dict[str, Any]] = []
    with _lock:
        state = load_portfolio()
        open_snapshot = [dict(p) for p in state["positions"]]

    for pos in open_snapshot:
        tid = int(pos["id"])
        sym = pos["symbol"]
        try:
            q = market_data.fetch_asset_data(sym, force_refresh=True)
        except Exception:
            continue
        if not q.get("market_open"):
            continue
        cur = float(q["price_eur"])
        side = pos["side"]
        entry = float(pos["entry_price_eur"])
        sl = float(pos["stop_loss_eur"]) if pos.get("stop_loss_eur") is not None else None
        tp = float(pos["take_profit_eur"]) if pos.get("take_profit_eur") is not None else None
        liq = float(pos.get("liquidation_price_eur") or 0.0)

        # Update peak price and ALWAYS evaluate v2.0 tiered profit protection against new_peak
        peak = float(pos.get("peak_price_eur") or entry)
        new_peak = peak
        if side == "LONG" and cur > peak:
            new_peak = _price_round(cur)
        elif side == "SHORT" and cur < peak:
            new_peak = _price_round(cur)

        new_sl, sl_updated, _tier_label = _compute_tiered_sl(side, entry, new_peak, sl)

        if new_peak != peak or sl_updated:
            with _lock:
                st = load_portfolio()
                for p in st["positions"]:
                    if int(p["id"]) == tid:
                        p["peak_price_eur"] = new_peak
                        if sl_updated:
                            p["stop_loss_eur"] = new_sl
                        break
                _save_portfolio(st)
            sl = new_sl

        # Evaluate triggers (Liquidation > Stop-Loss / Break-Even / Trailing > Take-Profit)
        trigger_reason: str | None = None
        note = ""
        if side == "LONG":
            be_ceiling = entry * 1.0045
            if liq > 0 and cur <= liq:
                trigger_reason = f"LIQUIDATION erreicht ({_fmt_price(cur)} ≤ {_fmt_price(liq)})"
                note = "Isolated Margin vollständig aufgebraucht – automatische Zwangsliquidation schützt das restliche Depot."
            elif sl is not None and cur <= sl:
                init_sl = pos.get("initial_stop_loss_eur")
                is_be = sl >= entry * 1.002 and sl <= be_ceiling
                is_trail = init_sl is not None and sl > float(init_sl)
                if is_be:
                    tag = "Break-Even-Stop"
                    note = "Break-Even-Schutz hat den Trade nach vorherigem Plus ohne Verlust (inkl. Gebührenpuffer) geschlossen."
                elif is_trail and cur > entry:
                    tag = "Trailing-Stop"
                    note = "Enger v2.0 Trailing-Stop hat aufgelaufene Gewinne sauber abgesichert."
                elif is_trail:
                    tag = "Trailing-Stop"
                    note = "Nachgezogener Stop-Loss hat das Abwärtsrisiko konsequent begrenzt."
                else:
                    tag = "Stop-Loss"
                    note = "Disziplinierter Stop-Loss hat weiteres Abwärtsrisiko begrenzt."
                trigger_reason = f"{tag} ausgelöst ({_fmt_price(cur)} ≤ {_fmt_price(sl)})"
            elif tp is not None and cur >= tp:
                trigger_reason = f"Take-Profit erreicht ({_fmt_price(cur)} ≥ {_fmt_price(tp)})"
                note = "Realistisches v2.0 Kursziel sauber getroffen – Gewinn automatisch gesichert."
        else:
            be_floor = entry * 0.9955
            if liq > 0 and cur >= liq:
                trigger_reason = f"LIQUIDATION erreicht ({_fmt_price(cur)} ≥ {_fmt_price(liq)})"
                note = "Isolated Margin der Short-Position aufgebraucht – automatische Zwangsliquidation schützt das restliche Depot."
            elif sl is not None and cur >= sl:
                init_sl = pos.get("initial_stop_loss_eur")
                is_be = sl <= entry * 0.998 and sl >= be_floor
                is_trail = init_sl is not None and sl < float(init_sl)
                if is_be:
                    tag = "Break-Even-Stop"
                    note = "Break-Even-Schutz hat die Short-Position nach vorherigem Plus ohne Verlust (inkl. Gebührenpuffer) geschlossen."
                elif is_trail and cur < entry:
                    tag = "Trailing-Stop"
                    note = "Enger v2.0 Trailing-Stop hat Short-Gewinne nach Abwärtsbewegung abgesichert."
                elif is_trail:
                    tag = "Trailing-Stop"
                    note = "Nachgezogener Stop-Loss hat den Short bei Gegenbewegung konsequent geschlossen."
                else:
                    tag = "Stop-Loss"
                    note = "Stop-Loss hat den Short bei Gegenbewegung konsequent geschlossen."
                trigger_reason = f"{tag} ausgelöst ({_fmt_price(cur)} ≥ {_fmt_price(sl)})"
            elif tp is not None and cur <= tp:
                trigger_reason = f"Take-Profit erreicht ({_fmt_price(cur)} ≤ {_fmt_price(tp)})"
                note = "Realistisches v2.0 Abwärtsziel sauber erreicht – Gewinn realisiert."

        if trigger_reason:
            closed = close_position(tid, reason=trigger_reason, closing_note=note)
            actions.append({"action": "CLOSED", "trade_id": tid, "symbol": sym, "reason": trigger_reason, "net_pnl_eur": closed["net_pnl_eur"]})

    return actions


def _cap_leverage(raw_leverage: float, category: str) -> float:
    """Prevent double-leverage blowout on already leveraged ETFs (max 1.5x)."""
    if category == "leveraged_etf":
        return min(float(raw_leverage), 1.5)
    return float(raw_leverage)


def _evaluate_setup(asset: dict[str, Any]) -> dict[str, Any] | None:
    """Detect v2.0 aggressive setups with realistic Take-Profits, Break-Even lock, and ETF leverage protection."""
    sym = asset["symbol"]
    name = asset["name"]
    category = str(asset.get("category") or "other")
    price = float(asset["price_eur"])
    rsi = float(asset["rsi14"])
    ema9 = float(asset["ema9"])
    ema21 = float(asset["ema21"])
    trend = asset["trend"]
    chg_1h = float(asset["chg_1h_pct"])
    chg_4h = float(asset["chg_4h_pct"])
    chg_24h = float(asset["chg_24h_pct"])
    chg_5d = float(asset["chg_5d_pct"])
    atr = float(asset["atr14_eur"])
    atr_pct = float(asset["atr14_pct"])
    pos_rng = float(asset["pos_in_24h_range"])
    score = float(asset["breakout_score"])

    # Setup A: Momentum-Breakout LONG (v2.0 tightened filter + +3.4% TP + Break-Even + 0.9% Trail)
    if (
        trend == "BULLISH"
        and chg_4h > 0.6
        and chg_1h > -0.8
        and (chg_4h > 0.9 or chg_24h > 1.8)
        and 50.0 <= rsi <= 68.0
    ):
        raw_lev = 5.0 if (chg_4h > 1.5 and chg_24h > 3.0 and 55 <= rsi <= 66) else (4.0 if chg_24h > 2.5 else 3.0)
        leverage = _cap_leverage(raw_lev, category)
        sl_dist = max(1.6 * atr, price * 0.020)
        tp_dist = max(2.8 * atr, price * 0.034)
        sl = _price_round(price - sl_dist)
        tp = _price_round(price + tp_dist)
        conviction = score + (10.0 if chg_4h > 1.0 else 0.0) + (5.0 if chg_24h > 3.0 else 0.0)
        etf_note = " (ETF-Hebelschutz: max. 1,5x wegen eingebautem ETF-Hebel)" if category == "leveraged_etf" else ""
        rationale = (
            f"Momentum-Breakout-LONG v2.0 in {name}: Der Kurzfristtrend ist klar bullisch (EMA9 {_fmt_price(ema9)} über EMA21 {_fmt_price(ema21)}), "
            f"bei stabilem Aufwärtsdruck ({chg_4h:+.2f} % in 4h, {chg_24h:+.2f} % in 24h, {chg_5d:+.2f} % in 5 Tagen). "
            f"Der RSI(14) liegt bei {rsi} – gesunder Schwung ohne Überhitzung. "
            f"Hebel: {leverage:g}x{etf_note}. Stop-Loss bei {_fmt_price(sl)}, realistisches Take-Profit-Ziel bei {_fmt_price(tp)} (+3,4 %). "
            f"Ab +1,3 % springt der Stopp auf Break-Even (+0,3 % Gebührenpuffer), ab +2,0 % zieht er eng mit 0,9 % Abstand nach."
        )
        return {
            "symbol": sym, "side": "LONG", "leverage": leverage, "sl": sl, "tp": tp,
            "trailing": 1.0, "tag": "Setup A: Momentum-Breakout", "conviction": conviction, "rationale": rationale,
        }

    # Setup B: Überverkaufter Rebound-Scalp LONG (v2.0 +3.2% TP)
    if rsi <= 32.0 and chg_24h <= -2.8 and pos_rng <= 32.0:
        raw_lev = 4.0 if (rsi <= 28.0 and atr_pct >= 0.9) else 3.0
        leverage = _cap_leverage(raw_lev, category)
        sl_dist = max(1.5 * atr, price * 0.019)
        tp_dist = max(2.6 * atr, price * 0.032)
        sl = _price_round(price - sl_dist)
        tp = _price_round(price + tp_dist)
        conviction = score + (35.0 - rsi) * 1.2
        etf_note = " (ETF-Hebelschutz: max. 1,5x)" if category == "leveraged_etf" else ""
        rationale = (
            f"Kontrazyklischer Rebound-LONG v2.0 in {name}: Nach scharfem Abverkauf ({chg_24h:+.2f} % in 24h, {chg_5d:+.2f} % in 5d) "
            f"handelt der Kurs tief in der 24h-Spanne ({pos_rng:.0f} %) bei stark überverkauftem RSI(14) von {rsi}. "
            f"Hebel: {leverage:g}x{etf_note}. Stop-Loss bei {_fmt_price(sl)}, schnelles Erholungsziel bei {_fmt_price(tp)} (+3,2 %). "
            f"Break-Even-Schutz greift ab +1,3 %, enger 0,9 %-Trailing-Stop ab +2,0 %."
        )
        return {
            "symbol": sym, "side": "LONG", "leverage": leverage, "sl": sl, "tp": tp,
            "trailing": 1.0, "tag": "Setup B: Rebound-Scalp", "conviction": conviction, "rationale": rationale,
        }

    # Setup C: Schwäche-Momentum SHORT (v2.0 -3.4% TP)
    if trend == "BEARISH" and chg_24h <= -1.6 and 28.0 <= rsi <= 47.0 and chg_4h <= -0.5:
        raw_lev = 4.0 if (chg_24h <= -3.0 and chg_4h <= -0.8) else 3.0
        leverage = _cap_leverage(raw_lev, category)
        sl_dist = max(1.6 * atr, price * 0.020)
        tp_dist = max(2.8 * atr, price * 0.034)
        sl = _price_round(price + sl_dist)
        tp = _price_round(price - tp_dist)
        conviction = score + abs(chg_24h) * 2.5 + (5.0 if chg_1h < 0 else 0.0)
        etf_note = " (ETF-Hebelschutz: max. 1,5x)" if category == "leveraged_etf" else ""
        rationale = (
            f"Schwäche-Momentum-SHORT v2.0 in {name}: Klare Abwärtsstruktur (EMA9 {_fmt_price(ema9)} unter EMA21 {_fmt_price(ema21)}) "
            f"mit anhaltendem Verkaufsdruck ({chg_4h:+.2f} % in 4h, {chg_24h:+.2f} % in 24h, {chg_5d:+.2f} % in 5d). "
            f"Der RSI(14) von {rsi} zeigt bärisches Momentum. Hebel: {leverage:g}x{etf_note}. "
            f"Stop-Loss bei {_fmt_price(sl)}, schnelles Abwärtsziel bei {_fmt_price(tp)} (-3,4 %). "
            f"Ab +1,3 % Gewinn sichert Break-Even (+0,3 % Puffer), ab +2,0 % zieht der Trailing-Stop eng mit 0,9 % nach."
        )
        return {
            "symbol": sym, "side": "SHORT", "leverage": leverage, "sl": sl, "tp": tp,
            "trailing": 1.0, "tag": "Setup C: Schwäche-SHORT", "conviction": conviction, "rationale": rationale,
        }

    # Setup D: Überkaufter Mean-Reversion SHORT (v2.0 -3.2% TP)
    if rsi >= 73.0 and ema21 > 0 and ((price - ema21) / ema21) * 100.0 >= 1.5:
        leverage = _cap_leverage(3.0, category)
        sl_dist = max(1.6 * atr, price * 0.020)
        tp_dist = max(2.6 * atr, price * 0.032)
        sl = _price_round(price + sl_dist)
        tp = _price_round(price - tp_dist)
        stretch_pct = ((price - ema21) / ema21) * 100.0
        conviction = score + (rsi - 70.0) * 1.8
        etf_note = " (ETF-Hebelschutz: max. 1,5x)" if category == "leveraged_etf" else ""
        rationale = (
            f"Überkaufter Mean-Reversion-SHORT v2.0 in {name}: Mit RSI(14) = {rsi} und +{stretch_pct:.2f} % über dem EMA21 "
            f"({_fmt_price(ema21)}) ist der Kurs kurzfristig heißgelaufen. Hebel: {leverage:g}x{etf_note}. "
            f"Stop-Loss bei {_fmt_price(sl)}, schnelles Rücksetzer-Ziel bei {_fmt_price(tp)} (-3,2 %) "
            f"mit Break-Even ab +1,3 % und 0,9 %-Trailing-Stop ab +2,0 %."
        )
        return {
            "symbol": sym, "side": "SHORT", "leverage": leverage, "sl": sl, "tp": tp,
            "trailing": 1.0, "tag": "Setup D: Mean-Reversion-SHORT", "conviction": conviction, "rationale": rationale,
        }

    return None


def _hold_minutes(opened_at: str) -> float:
    try:
        s = dt.datetime.fromisoformat(opened_at)
        if s.tzinfo is None:
            s = s.astimezone()
        return max(0.0, (_now_local() - s).total_seconds() / 60.0)
    except Exception:
        return 0.0


def run_aggressive_strategy_cycle() -> dict[str, Any]:
    """Run one full automated v2.0 strategy cycle: tiered risk checks, disciplined exits, and new entries."""
    actions: list[dict[str, Any]] = []

    # 1. Enforce Liquidation / SL / Break-Even / Tiered Trailing / TP
    risk_actions = check_risk_triggers()
    actions.extend(risk_actions)

    # 2. Scan all currently open live markets
    live_assets = market_data.scan_watchlist(only_open=True, force_refresh=True)
    asset_map = {a["symbol"]: a for a in live_assets}

    with _lock:
        state = load_portfolio()
        state["last_auto_cycle_at"] = _now_iso()
        _save_portfolio(state)
        open_positions = [dict(p) for p in state["positions"]]

    # 3. Disciplined v2.0 exits: lock profit on reversal OR capitulation only after >= 180 min hold
    for pos in open_positions:
        sym = pos["symbol"]
        asset = asset_map.get(sym)
        if not asset:
            continue
        side = pos["side"]
        cur = float(asset["price_eur"])
        entry = float(pos["entry_price_eur"])
        rsi = float(asset["rsi14"])
        trend = asset["trend"]
        chg_4h = float(asset["chg_4h_pct"])
        move_in_favor_pct = ((cur - entry) / entry) * 100.0 if side == "LONG" else ((entry - cur) / entry) * 100.0
        held_min = _hold_minutes(str(pos.get("opened_at", "")))

        reversal_hit = False
        rev_reason = ""
        rev_note = ""

        # Rule 1: Profit-Taking Reversal Exit (lock in >= +1.5% profit if trend flips against us)
        if side == "LONG" and move_in_favor_pct >= 1.5 and trend == "BEARISH" and rsi < 46.0 and chg_4h < -1.0:
            reversal_hit = True
            rev_reason = f"Gewinn-Sicherung bei Trendwechsel (+{move_in_favor_pct:.2f} %, BEARISH, RSI {rsi}, 4h {chg_4h:+.2f} %)"
            rev_note = "v2.0 Gewinnmitnahme: Deutlicher Kursgewinn wurde sofort gesichert, als das Momentum nach unten kippte."
        elif side == "SHORT" and move_in_favor_pct >= 1.5 and trend == "BULLISH" and rsi > 54.0 and chg_4h > 1.0:
            reversal_hit = True
            rev_reason = f"Gewinn-Sicherung bei Trendwechsel (+{move_in_favor_pct:.2f} %, BULLISH, RSI {rsi}, 4h {chg_4h:+.2f} %)"
            rev_note = "v2.0 Gewinnmitnahme: Short-Gewinn wurde sofort gesichert, als das Momentum nach oben drehte."
        # Rule 2: Capitulation Exit only after >= 180 min hold and extreme opposite breakdown
        elif side == "LONG" and held_min >= 180.0 and move_in_favor_pct < 0.0 and trend == "BEARISH" and rsi < 32.0 and chg_4h < -2.2:
            reversal_hit = True
            rev_reason = f"Kapitulations-Ausstieg nach {int(held_min)}m ({move_in_favor_pct:+.2f} %, BEARISH, RSI {rsi}, 4h {chg_4h:+.2f} %)"
            rev_note = "v2.0 Schutz: Nach über 3h Haltedauer extremer Abwärtsbruch – Verlust begrenzt, ohne bei kleinen Dips ausgeschüttelt zu werden."
        elif side == "SHORT" and held_min >= 180.0 and move_in_favor_pct < 0.0 and trend == "BULLISH" and rsi > 68.0 and chg_4h > 2.2:
            reversal_hit = True
            rev_reason = f"Kapitulations-Ausstieg nach {int(held_min)}m ({move_in_favor_pct:+.2f} %, BULLISH, RSI {rsi}, 4h {chg_4h:+.2f} %)"
            rev_note = "v2.0 Schutz: Nach über 3h Haltedauer extremer Aufwärtsbruch gegen Short – Verlust begrenzt."

        if reversal_hit:
            closed = close_position(
                int(pos["id"]),
                reason=f"Aktiver Strategie-Ausstieg: {rev_reason}",
                closing_note=rev_note,
            )
            actions.append({"action": "REVERSAL_EXIT", "trade_id": pos["id"], "symbol": sym, "net_pnl_eur": closed["net_pnl_eur"], "reason": rev_reason})

    # 4. Look for fresh aggressive entries if slots, daily limit, and cash allow
    with _lock:
        state = load_portfolio()
        max_pos = int(state["max_open_positions"])
        max_daily = int(state["max_daily_trades"])
        cash = float(state["cash_eur"])
        held_symbols = {p["symbol"] for p in state["positions"]}
        open_count = len(state["positions"])
        daily_count = _count_trades_today(state)

    slots_left = max(0, max_pos - open_count)
    daily_left = max(0, max_daily - daily_count)

    if slots_left > 0 and daily_left > 0 and cash >= 2500.0:
        candidates: list[dict[str, Any]] = []
        with _lock:
            state_snap = load_portfolio()
        for asset in live_assets:
            sym = asset["symbol"]
            if sym in held_symbols or _is_on_cooldown(state_snap, sym):
                continue
            setup = _evaluate_setup(asset)
            if setup:
                candidates.append(setup)

        candidates.sort(key=lambda s: float(s["conviction"]), reverse=True)
        # Open up to 2 fresh trades per cycle to avoid deploying everything at one single minute
        to_open = min(slots_left, daily_left, 2)
        for setup in candidates[:to_open]:
            with _lock:
                cur_cash = float(load_portfolio()["cash_eur"])
            if cur_cash < 2500.0:
                break
            # Aggressive sizing: 35% of free cash, clamped between 2500 € and 5500 €
            margin = round(min(5500.0, max(2500.0, cur_cash * 0.35)), 2)
            if cur_cash < margin * 1.01:
                margin = round(cur_cash * 0.90, 2)
            try:
                pos = open_position(
                    symbol=setup["symbol"],
                    side=setup["side"],
                    margin_eur=margin,
                    leverage=setup["leverage"],
                    stop_loss_eur=setup["sl"],
                    take_profit_eur=setup["tp"],
                    rationale=setup["rationale"],
                    strategy_tag=setup["tag"],
                    trailing_stop_pct=setup["trailing"],
                )
                actions.append(
                    {
                        "action": "OPENED",
                        "trade_id": pos["id"],
                        "symbol": pos["symbol"],
                        "side": pos["side"],
                        "margin_eur": pos["margin_eur"],
                        "leverage": pos["leverage"],
                        "tag": pos["strategy_tag"],
                    }
                )
            except Exception as exc:
                actions.append({"action": "SKIPPED", "symbol": setup["symbol"], "error": str(exc)})

    return {
        "timestamp": _now_iso(),
        "open_markets_scanned": len(live_assets),
        "actions": actions,
    }
