"""Local web dashboard server + background auto-trading daemon for the 25.000 EUR paper-trading system."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import engine
import market_data

HOST = "127.0.0.1"
PORT = 8765
STATIC_DIR = Path(__file__).resolve().parent / "static"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
INDEX_FILE = STATIC_DIR / "index.html"
ICO_FILE = ASSETS_DIR / "smartpaper.ico"
PNG_FILE = ASSETS_DIR / "smartpaper.png"
BASE_DIR = Path(__file__).resolve().parent
CLOUD_SYNC_FLAG = BASE_DIR / "data" / "cloud_sync.flag"

_stop_event = threading.Event()
_daemon_status: dict[str, Any] = {
    "last_risk_check_at": None,
    "last_snapshot_at": None,
    "last_auto_cycle_at": None,
    "last_auto_result": None,
    "last_git_sync_at": None,
    "cloud_sync_active": False,
}
_daemon_lock = threading.Lock()


def _is_cloud_sync_active() -> bool:
    return CLOUD_SYNC_FLAG.exists()


def _git_pull_sync() -> None:
    """Pull latest 24/7 cloud trades from GitHub without overwriting local files."""
    subprocess.run(
        ["git", "pull", "--ff-only"],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=25,
        check=False,
    )


def _background_loop() -> None:
    """Every 60s check risk triggers (or pull from GitHub every 2m in cloud-sync mode); every 5m snapshot; every N min auto-trade."""
    last_snapshot_ts = 0.0
    last_git_sync_ts = 0.0
    last_cycle_ts = time.time()  # wait one interval after start so startup doesn't double-open manual wave

    while not _stop_event.is_set():
        now = time.time()
        cloud_active = _is_cloud_sync_active()
        with _daemon_lock:
            _daemon_status["cloud_sync_active"] = cloud_active

        if cloud_active:
            # In cloud-sync mode GitHub Actions is the sole 24/7 trader (avoids merge conflicts)
            if now - last_git_sync_ts >= 120.0:
                try:
                    _git_pull_sync()
                    last_git_sync_ts = now
                    with _daemon_lock:
                        _daemon_status["last_git_sync_at"] = engine._now_iso()
                except Exception as exc:
                    with _daemon_lock:
                        _daemon_status["last_error"] = f"Git-Sync Fehler: {exc}"
            _stop_event.wait(60.0)
            continue

        # 1. Check SL / TP / Trailing / Liquidation every 60s
        try:
            actions = engine.check_risk_triggers()
            with _daemon_lock:
                _daemon_status["last_risk_check_at"] = engine._now_iso()
                if actions:
                    _daemon_status["last_risk_actions"] = actions
        except Exception as exc:
            with _daemon_lock:
                _daemon_status["last_error"] = f"Risk-Check Fehler: {exc}"

        # 2. Record equity snapshot every 5 minutes
        if now - last_snapshot_ts >= 300.0:
            try:
                engine.record_equity_snapshot()
                last_snapshot_ts = now
                with _daemon_lock:
                    _daemon_status["last_snapshot_at"] = engine._now_iso()
            except Exception as exc:
                with _daemon_lock:
                    _daemon_status["last_error"] = f"Snapshot Fehler: {exc}"

        # 3. Auto-trade cycle every auto_trade_interval_min (default 30 min)
        try:
            st = engine.load_portfolio()
            auto_on = bool(st.get("auto_trade_enabled", True))
            interval_sec = max(5, int(st.get("auto_trade_interval_min", 30))) * 60.0
            if auto_on and (now - last_cycle_ts >= interval_sec):
                res = engine.run_aggressive_strategy_cycle()
                last_cycle_ts = now
                with _daemon_lock:
                    _daemon_status["last_auto_cycle_at"] = res.get("timestamp")
                    _daemon_status["last_auto_result"] = res
        except Exception as exc:
            with _daemon_lock:
                _daemon_status["last_error"] = f"Auto-Cycle Fehler: {exc}"

        _stop_event.wait(60.0)


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output clean
        return

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw else {}

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                html = INDEX_FILE.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html)
                return

            if path in ("/favicon.ico", "/assets/smartpaper.ico"):
                if ICO_FILE.exists():
                    data = ICO_FILE.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/x-icon")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "public, max-age=3600")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self._send_json({"error": "Icon nicht gefunden"}, status=HTTPStatus.NOT_FOUND)
                return

            if path == "/assets/smartpaper.png":
                if PNG_FILE.exists():
                    data = PNG_FILE.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "public, max-age=3600")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self._send_json({"error": "Icon PNG nicht gefunden"}, status=HTTPStatus.NOT_FOUND)
                return

            if path == "/api/state":
                force = qs.get("force", ["0"])[0] == "1"
                state = engine.evaluate_portfolio(force_refresh=force)
                cloud_active = _is_cloud_sync_active()
                state["cloud_sync_active"] = cloud_active
                with _daemon_lock:
                    d = dict(_daemon_status)
                    d["cloud_sync_active"] = cloud_active
                    state["daemon"] = d
                self._send_json(state)
                return

            if path == "/api/scan":
                force = qs.get("force", ["0"])[0] == "1"
                open_only = qs.get("open_only", ["0"])[0] == "1"
                rows = market_data.scan_watchlist(only_open=open_only, force_refresh=force)
                self._send_json({"items": rows, "fetched_at": engine._now_iso(), "count": len(rows)})
                return

            if path == "/api/journal":
                text = engine.JOURNAL_FILE.read_text(encoding="utf-8") if engine.JOURNAL_FILE.exists() else ""
                st = engine.load_portfolio()
                self._send_json(
                    {
                        "markdown": text,
                        "open_trades": st.get("positions", []),
                        "closed_trades": list(reversed(st.get("closed_trades", []))),
                    }
                )
                return

            self._send_json({"error": "Endpoint nicht gefunden"}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()

            if path == "/api/trade":
                symbol = str(body.get("symbol") or "").upper().strip()
                side = str(body.get("side") or "LONG").upper().strip()
                margin_eur = float(body.get("margin_eur") or 0)
                leverage = float(body.get("leverage") or 3)
                sl = body.get("stop_loss_eur")
                tp = body.get("take_profit_eur")
                trailing = body.get("trailing_stop_pct")
                rationale = str(body.get("rationale") or "").strip() or "Manueller aggressiver Trade über das Dashboard."
                tag = str(body.get("strategy_tag") or f"Manuell {side}").strip()
                pos = engine.open_position(
                    symbol=symbol,
                    side=side,
                    margin_eur=margin_eur,
                    leverage=leverage,
                    stop_loss_eur=float(sl) if sl not in (None, "", 0) else None,
                    take_profit_eur=float(tp) if tp not in (None, "", 0) else None,
                    rationale=rationale,
                    strategy_tag=tag,
                    trailing_stop_pct=float(trailing) if trailing not in (None, "", 0) else None,
                )
                self._send_json({"ok": True, "position": pos})
                return

            if path == "/api/close":
                trade_id = int(body.get("trade_id") or 0)
                reason = str(body.get("reason") or "Manuell über Dashboard geschlossen")
                note = str(body.get("note") or "")
                closed = engine.close_position(trade_id=trade_id, reason=reason, closing_note=note)
                self._send_json({"ok": True, "closed": closed})
                return

            if path == "/api/run-cycle":
                result = engine.run_aggressive_strategy_cycle()
                with _daemon_lock:
                    _daemon_status["last_auto_cycle_at"] = result.get("timestamp")
                    _daemon_status["last_auto_result"] = result
                self._send_json({"ok": True, "result": result})
                return

            if path == "/api/toggle-auto":
                enabled = body.get("enabled")
                res = engine.toggle_auto_trade(None if enabled is None else bool(enabled))
                self._send_json({"ok": True, **res})
                return

            self._send_json({"error": "Endpoint nicht gefunden"}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    engine.init_portfolio(force=False)
    worker = threading.Thread(target=_background_loop, name="AutoTraderDaemon", daemon=True)
    worker.start()

    server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    print(f"Paper-Trading Dashboard läuft auf http://{HOST}:{PORT}")
    print("Drücke Strg+C zum Beenden.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _stop_event.set()
        server.server_close()


if __name__ == "__main__":
    main()
