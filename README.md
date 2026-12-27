# Virtuelles Handeln von Michael

Ein transparentes **24/7 Paper-Trading-Depot** mit **25.000 € virtuellem Spielgeld** und **echten Live-Börsenkursen** (Yahoo Finance).

> **Wichtiger Hinweis:** Es wird ausschließlich **100 % virtuelles Spielgeld** gehandelt. Es gibt **keine Echtgeld-Verbindung**, keine Bankdaten, keine API-Schlüssel und keine Anlageberatung.

## Überblick
- **Name:** Virtuelles Handeln von Michael
- **Startkapital:** 25.000,00 € (Spielgeld)
- **Strategie:** Aggressiv / Maximales Risiko (Momentum, Hebel 1x–5x, Long & Short, Isolated Margin)
- **Datenquelle:** Echte Live-Kurse über Yahoo Finance (Krypto 24/7 sowie werktags US-Hebel-ETFs & Aktien)
- **Gebührenmodell:** Realistische 0,10 % Taker-Gebühr pro Order-Seite
- **Automatik:** Läuft rund um die Uhr alle **15 Minuten** über GitHub Actions – auch wenn der eigene PC ausgeschaltet ist
- **Transparenz:** Jeder Kauf, Verkauf, Stop-Loss und Take-Profit wird automatisch samt Begründung und verständlicher Fachbegriff-Erklärung im [TRADETAGEBUCH.md](TRADETAGEBUCH.md) protokolliert

## Aufbau
- `docs/` – Öffentliches Live-Dashboard im Smartbroker+-Stil (GitHub Pages)
- `data/` – Portfolio-Status (`portfolio.json`) & Equity-Verlauf (`equity_history.json`)
- `TRADETAGEBUCH.md` – Chronologisches Trade-Tagebuch mit Erklärungen aller Fachbegriffe
- `cloud_cycle.py` – 24/7 Handelszyklus & Export des Web-Dashboards
- `engine.py` / `market_data.py` – Handelslogik, Risikosteuerung & technische Indikatoren
