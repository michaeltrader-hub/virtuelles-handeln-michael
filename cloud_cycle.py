"""24/7 Cloud trading cycle & static GitHub Pages exporter for 'Virtuelles Handeln von Michael'."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import engine
import market_data

BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
DOCS_DATA_DIR = DOCS_DIR / "data"
DOCS_ASSETS_DIR = DOCS_DIR / "assets"
STATIC_INDEX = BASE_DIR / "static" / "index.html"
ASSETS_ICO = BASE_DIR / "assets" / "smartpaper.ico"
ASSETS_PNG = BASE_DIR / "assets" / "smartpaper.png"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def export_static_site() -> dict[str, Any]:
    """Export static GitHub Pages dashboard + JSON snapshots into docs/."""
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DATA_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    # Disable Jekyll processing on GitHub Pages
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    # Copy icons
    if ASSETS_ICO.exists():
        shutil.copy2(ASSETS_ICO, DOCS_DIR / "favicon.ico")
        shutil.copy2(ASSETS_ICO, DOCS_ASSETS_DIR / "smartpaper.ico")
    if ASSETS_PNG.exists():
        shutil.copy2(ASSETS_PNG, DOCS_ASSETS_DIR / "smartpaper.png")

    # Inject static-mode flag into docs/index.html
    html = STATIC_INDEX.read_text(encoding="utf-8")
    static_flag = "  <script>window.SMARTPAPER_STATIC = true;</script>\n</head>"
    if "window.SMARTPAPER_STATIC = true;" not in html:
        if "</head>" not in html:
            raise ValueError("Konnte </head> in static/index.html nicht finden.")
        html = html.replace("</head>", static_flag, 1)
    _atomic_write_text(DOCS_DIR / "index.html", html)

    # Export state.json
    state = engine.evaluate_portfolio(force_refresh=True)
    state["read_only"] = True
    state["cloud_mode"] = True
    state["display_owner"] = "Michael"
    _atomic_write_json(DOCS_DATA_DIR / "state.json", state)

    # Export scan.json
    scan_items = market_data.scan_watchlist(only_open=False, force_refresh=False)
    _atomic_write_json(
        DOCS_DATA_DIR / "scan.json",
        {
            "items": scan_items,
            "fetched_at": engine._now_iso(),
            "count": len(scan_items),
        },
    )

    # Export journal.json
    md = engine.JOURNAL_FILE.read_text(encoding="utf-8") if engine.JOURNAL_FILE.exists() else ""
    raw_portfolio = engine.load_portfolio()
    _atomic_write_json(
        DOCS_DATA_DIR / "journal.json",
        {
            "markdown": md,
            "open_trades": raw_portfolio.get("positions", []),
            "closed_trades": list(reversed(raw_portfolio.get("closed_trades", []))),
        },
    )

    return {
        "equity_eur": state["total_equity_eur"],
        "open_count": state["open_count"],
        "closed_count": state["closed_count"],
        "scan_count": len(scan_items),
        "exported_at": state["updated_at"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloud Auto-Trader & Static Site Exporter")
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="Nur statisches docs/-Dashboard exportieren, ohne neue Trades zu eröffnen oder zu schließen.",
    )
    args = parser.parse_args()

    engine.init_portfolio(force=False)

    if not args.export_only:
        cycle_res = engine.run_aggressive_strategy_cycle()
        snap = engine.record_equity_snapshot()
        print(
            f"Strategie-Zyklus abgeschlossen ({cycle_res['open_markets_scanned']} Live-Märkte) | "
            f"Aktionen: {len(cycle_res['actions'])} | Equity: {snap['total_equity_eur']:.2f} €"
        )
        for act in cycle_res["actions"]:
            print(f"  -> {act}")
    else:
        print("Export-only Modus: keine neuen Trades ausgeführt.")

    summary = export_static_site()
    print(
        f"Statisches Dashboard nach docs/ exportiert: "
        f"Equity={summary['equity_eur']:.2f} € | Offen={summary['open_count']} | "
        f"Geschlossen={summary['closed_count']} | Scan={summary['scan_count']} Werte"
    )


if __name__ == "__main__":
    main()
