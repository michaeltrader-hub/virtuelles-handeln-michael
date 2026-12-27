"""CLI interface for the aggressive 25.000 EUR paper-trading system."""

from __future__ import annotations

import argparse
import json
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import engine
import market_data


def _fmt_eur(val: float) -> str:
    s = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def _fmt_price(val: float) -> str:
    if abs(val) >= 100:
        return f"{val:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
    if abs(val) >= 1:
        return f"{val:,.4f} €".replace(",", "X").replace(".", ",").replace("X", ".")
    if abs(val) >= 0.01:
        return f"{val:,.5f} €".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{val:,.8f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def cmd_init(args: argparse.Namespace) -> None:
    st = engine.init_portfolio(force=args.force)
    print(f"Depot bereit: {_fmt_eur(st['starting_capital_eur'])} Startkapital | Cash: {_fmt_eur(st['cash_eur'])}")
    print(f"Strategie: {st['strategy_name']}")
    print(f"Tagebuch: {engine.JOURNAL_FILE}")


def cmd_scan(args: argparse.Namespace) -> None:
    rows = market_data.scan_watchlist(only_open=args.open_only, force_refresh=True)
    header = (
        f"{'Symbol':12s} | {'Status':11s} | {'Kurs (EUR)':>13s} | {'RSI':>5s} | {'Trend':7s} | "
        f"{'1h%':>6s} | {'4h%':>6s} | {'24h%':>6s} | {'5d%':>6s} | {'ATR%':>5s} | {'Rng%':>5s} | {'Score':>5s}"
    )
    print(header)
    print("-" * len(header))
    for r in rows:
        if "error" in r:
            print(f"{r['symbol']:12s} | {'FEHLER':11s} | {r['error']}")
            continue
        status = "LIVE" if r["market_open"] else "GESCHLOSSEN"
        print(
            f"{r['symbol']:12s} | {status:11s} | {_fmt_price(r['price_eur']):>13s} | {r['rsi14']:5.1f} | "
            f"{r['trend']:7s} | {r['chg_1h_pct']:+5.2f}% | {r['chg_4h_pct']:+5.2f}% | "
            f"{r['chg_24h_pct']:+5.2f}% | {r['chg_5d_pct']:+5.2f}% | {r['atr14_pct']:4.2f}% | "
            f"{r['pos_in_24h_range']:4.1f}% | {r['breakout_score']:5.1f}"
        )


def _cmd_trade(args: argparse.Namespace, side: str) -> None:
    pos = engine.open_position(
        symbol=args.symbol,
        side=side,
        margin_eur=args.margin,
        leverage=args.leverage,
        stop_loss_eur=args.sl,
        take_profit_eur=args.tp,
        rationale=args.reason,
        strategy_tag=args.tag or f"Manuell {side}",
        trailing_stop_pct=args.trailing,
    )
    print(f"Trade #{pos['id']} ERÖFFNET: {pos['side']} {pos['symbol']} ({pos['leverage']:g}x)")
    print(f"  Einstieg: {_fmt_price(pos['entry_price_eur'])} | Margin: {_fmt_eur(pos['margin_eur'])} | Positionswert: {_fmt_eur(pos['notional_eur'])}")
    print(f"  Gebühr:   {_fmt_eur(pos['entry_fee_eur'])} | SL: {pos['stop_loss_eur']} | TP: {pos['take_profit_eur']} | Liq: {pos['liquidation_price_eur']}")


def cmd_close(args: argparse.Namespace) -> None:
    closed = engine.close_position(trade_id=args.id, reason=args.reason, closing_note=args.note or "")
    print(f"Trade #{closed['id']} GESCHLOSSEN: {closed['side']} {closed['symbol']} | Netto G/V: {_fmt_eur(closed['net_pnl_eur'])} ({closed['roi_margin_pct']:+.2f} % auf Margin)")


def cmd_status(args: argparse.Namespace) -> None:
    ev = engine.evaluate_portfolio(force_refresh=True)
    if args.json:
        print(json.dumps(ev, ensure_ascii=False, indent=2))
        return
    print("=" * 88)
    print(f"AGGRESSIVES PAPER-DEPOT  |  Gesamtkapital: {_fmt_eur(ev['total_equity_eur'])}  ({ev['total_return_eur']:+,.2f} € / {ev['total_return_pct']:+.2f} %)")
    print(f"Freies Cash: {_fmt_eur(ev['cash_eur'])}  |  Margin gebunden: {_fmt_eur(ev['invested_margin_eur'])}  |  Exposure: {_fmt_eur(ev['total_notional_eur'])} ({ev['effective_leverage']:.2f}x)")
    print(f"Offener G/V: {_fmt_eur(ev['unrealized_pnl_eur'])}  |  Realisierter G/V: {_fmt_eur(ev['realized_pnl_eur'])}  |  Gebühren: {_fmt_eur(ev['total_fees_paid_eur'])}")
    print(f"Positionen: {ev['open_count']}/{ev['max_open_positions']}  |  Trades heute: {ev['trades_today']}/{ev['max_daily_trades']}  |  Win-Rate: {ev['win_rate_pct']:.1f} % ({ev['closed_count']} geschlossen)")
    print(f"Auto-Trader: {'AKTIV' if ev['auto_trade_enabled'] else 'PAUSIERT'} (alle {ev['auto_trade_interval_min']} Min)")
    print("=" * 88)
    if ev["positions"]:
        print("\nOFFENE POSITIONEN:")
        for p in ev["positions"]:
            print(
                f"  #{p['id']} {p['side']:5s} {p['symbol']:11s} {p['leverage']:g}x | Margin: {_fmt_eur(p['margin_eur'])} | "
                f"Entry: {_fmt_price(p['entry_price_eur'])} -> Live: {_fmt_price(p['current_price_eur'])} | "
                f"G/V: {_fmt_eur(p['net_est_pnl_eur'])} ({p['roi_margin_pct']:+.2f} %) | "
                f"SL: {p['stop_loss_eur']} | TP: {p['take_profit_eur']} | Liq: {p['liquidation_price_eur']}"
            )
    else:
        print("\nKeine offenen Positionen.")


def cmd_check(_args: argparse.Namespace) -> None:
    actions = engine.check_risk_triggers()
    print(json.dumps(actions, ensure_ascii=False, indent=2))


def cmd_auto_cycle(_args: argparse.Namespace) -> None:
    result = engine.run_aggressive_strategy_cycle()
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Aggressives 25.000 EUR Paper-Trading CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Depot initialisieren")
    p_init.add_argument("--force", action="store_true", help="Bestehendes Depot überschreiben")
    p_init.set_defaults(func=cmd_init)

    p_scan = sub.add_parser("scan", help="Live-Watchlist scannen")
    p_scan.add_argument("--open-only", action="store_true", help="Nur geöffnete Live-Märkte anzeigen")
    p_scan.set_defaults(func=cmd_scan)

    for cmd_name, side in [("buy", "LONG"), ("short", "SHORT")]:
        p = sub.add_parser(cmd_name, help=f"{side}-Position eröffnen")
        p.add_argument("--symbol", required=True)
        p.add_argument("--margin", type=float, required=True)
        p.add_argument("--leverage", type=float, default=3.0)
        p.add_argument("--sl", type=float, default=None)
        p.add_argument("--tp", type=float, default=None)
        p.add_argument("--trailing", type=float, default=None)
        p.add_argument("--tag", default="")
        p.add_argument("--reason", required=True)
        p.set_defaults(func=lambda a, s=side: _cmd_trade(a, s))

    p_close = sub.add_parser("close", help="Position schließen")
    p_close.add_argument("--id", type=int, required=True)
    p_close.add_argument("--reason", default="Manuell geschlossen")
    p_close.add_argument("--note", default="")
    p_close.set_defaults(func=cmd_close)

    p_status = sub.add_parser("status", help="Live-Portfolio-Status anzeigen")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_check = sub.add_parser("check", help="SL/TP/Trailing/Liquidation prüfen")
    p_check.set_defaults(func=cmd_check)

    p_auto = sub.add_parser("auto-cycle", help="Aggressiven Strategie-Zyklus ausführen")
    p_auto.set_defaults(func=cmd_auto_cycle)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
