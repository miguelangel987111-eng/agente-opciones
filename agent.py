"""
Agente de alertas de opciones (calls/puts) — Zyra edition.

Monitorea una watchlist en velas de 5 min durante el horario de mercado,
detecta setups, escoge el contrato y manda la alerta a Telegram.
NO ejecuta órdenes. Tú decides y ejecutas en Robinhood.

Además hace forward-testing: cada señal queda en signals.csv y el agente
marca si tocó TARGET o STOP primero. Ese archivo es tu verdad.

Uso:
    python agent.py            # loop en vivo
    python agent.py --once     # un escaneo y sale (para probar)
    python agent.py --report   # estadísticas de señales pasadas
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, date
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from strategy import (check_signal, daily_bias, intraday_regime, add_indicators,
                      pick_contract, resolve_outcome)

NY = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
SIGNALS_CSV = HERE / "signals.csv"

# ============================================================ CONFIG
CONFIG = {
    # Watchlist: líquidos, spreads estrechos. Ajusta a lo que tú operas.
    "watchlist": ["SPY", "QQQ", "AAPL", "NVDA", "TSLA", "AMD", "META", "MSFT", "AMZN"],
    "market_symbol": "SPY",

    # Horario (hora NY). Evita los primeros 15 min y la última media hora.
    "start_time": "09:45",
    "end_time": "15:30",          # el robot sigue vigilando (resolver señales) hasta aquí
    "last_entry_time": "13:30",   # 0DTE: no más alertas nuevas después de 1:30 pm NY (10:30 am CA)
    "scan_every_sec": 60,
    "cooldown_min": 60,          # no repetir señal del mismo ticker en 60 min

    # Señal
    "cross_lookback": 2,
    "vol_mult": 1.3,
    "rsi_call_min": 52, "rsi_call_max": 70,
    "rsi_put_min": 30, "rsi_put_max": 48,
    "require_daily_bias": True,
    "atr_stop_mult": 1.2,
    "reward_risk": 2.0,

    # Contrato — estilo de Miguel: 0DTE (o lo más cercano), prima barata
    "dte_min": 0, "dte_max": 2,
    "delta_min": 0.20, "delta_max": 0.45, "target_delta": 0.30,
    "max_spread_pct": 0.10,
    "max_premium": 0.80,         # $ por acción (= $80 por contrato máximo)

    # Riesgo — cuenta de $1,000
    "account_size": 1000,
    "risk_per_trade_pct": 0.03,  # máx $30 de pérdida por trade
    "option_stop_pct": 0.50,     # 0DTE: sales si la opción pierde 50%
    "max_alerts_per_day": 4,
    "max_trades_note": 3,        # recordatorio: máx 3 trades por día
}
# ====================================================================


def load_env():
    # llaves.txt (fácil de ver en el celular) o .env
    env = HERE / "llaves.txt"
    if not env.exists():
        env = HERE / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
KEY = os.getenv("ALPACA_API_KEY")
SECRET = os.getenv("ALPACA_SECRET_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID") or (
    (HERE / "chat_id.txt").read_text().strip() if (HERE / "chat_id.txt").exists() else "")
STOCK_FEED = os.getenv("ALPACA_STOCK_FEED", "iex")          # iex gratis, sip pago
OPT_FEED = os.getenv("ALPACA_OPTIONS_FEED", "indicative")   # indicative gratis, opra pago


# ------------------------------------------------------------ data
def clients():
    from alpaca.data.historical import StockHistoricalDataClient, OptionHistoricalDataClient
    from alpaca.trading.client import TradingClient
    if not KEY or not SECRET:
        sys.exit("Faltan ALPACA_API_KEY / ALPACA_SECRET_KEY en llaves.txt")
    return (StockHistoricalDataClient(KEY, SECRET),
            OptionHistoricalDataClient(KEY, SECRET),
            TradingClient(KEY, SECRET, paper=True))


def get_bars(stock_client, symbols, timeframe, days):
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.enums import DataFeed
    req = StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=timeframe,
        start=datetime.now(NY) - timedelta(days=days),
        feed=DataFeed(STOCK_FEED),
    )
    df = stock_client.get_stock_bars(req).df
    out = {}
    if df.empty:
        return out
    for sym in symbols:
        if sym in df.index.get_level_values(0):
            d = df.xs(sym, level=0).copy()
            d.index = pd.to_datetime(d.index).tz_convert(NY)
            out[sym] = d[["open", "high", "low", "close", "volume"]]
    return out


def closed_only(df: pd.DataFrame, minutes=5) -> pd.DataFrame:
    """Quita la vela en formación (la que aún no cierra)."""
    now = datetime.now(NY)
    return df[df.index + pd.Timedelta(minutes=minutes) <= now]


OCC = re.compile(r"^([A-Z]+)(\d{6})([CP])(\d{8})$")


def get_chain(opt_client, symbol, side, spot):
    from alpaca.data.requests import OptionChainRequest
    from alpaca.data.enums import OptionsFeed
    from alpaca.trading.enums import ContractType
    today = date.today()
    req = OptionChainRequest(
        underlying_symbol=symbol,
        feed=OptionsFeed(OPT_FEED),
        type=ContractType.CALL if side == "CALL" else ContractType.PUT,
        expiration_date_gte=today + timedelta(days=CONFIG["dte_min"]),
        expiration_date_lte=today + timedelta(days=CONFIG["dte_max"]),
        strike_price_gte=round(spot * 0.90, 2),
        strike_price_lte=round(spot * 1.10, 2),
    )
    snaps = opt_client.get_option_chain(req)
    rows = []
    for occ, s in snaps.items():
        m = OCC.match(occ)
        if not m or not s.latest_quote:
            continue
        exp = datetime.strptime(m.group(2), "%y%m%d").date()
        g = s.greeks
        rows.append({
            "occ_symbol": occ, "strike": int(m.group(4)) / 1000, "expiration": exp,
            "dte": (exp - today).days,
            "bid": s.latest_quote.bid_price, "ask": s.latest_quote.ask_price,
            "delta": g.delta if g else None, "theta": g.theta if g else None,
            "iv": s.implied_volatility,
        })
    return rows


def autodetect_chat_id():
    """Si no hay TELEGRAM_CHAT_ID, lo saca del último 'hola' que le mandaste al bot
    y lo guarda en llaves.txt. Así no tienes que buscarlo a mano."""
    global TG_CHAT
    if not TG_TOKEN or TG_CHAT:
        return
    try:
        r = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates", timeout=10).json()
    except Exception as e:
        print("No pude hablar con Telegram:", e)
        return
    if not r.get("ok"):
        print("❌ El token de Telegram está mal copiado. Revísalo en llaves.txt.")
        return
    chats = [u["message"]["chat"]["id"] for u in r.get("result", []) if u.get("message")]
    if not chats:
        print("❌ Todavía no le has escrito a tu bot. Ábrelo en Telegram, "
              "mándale 'hola' y vuelve a correr la prueba.")
        return
    TG_CHAT = str(chats[-1])
    (HERE / "chat_id.txt").write_text(TG_CHAT + "\n")   # se guarda para las próximas veces
    f = HERE / "llaves.txt"
    if f.exists():
        lines = [f"TELEGRAM_CHAT_ID={TG_CHAT}" if l.startswith("TELEGRAM_CHAT_ID") else l
                 for l in f.read_text().splitlines()]
        f.write_text("\n".join(lines) + "\n")
    print(f"✅ Encontré tu chat de Telegram ({TG_CHAT}) y lo guardé.")


# ------------------------------------------------------------ alertas
def send(msg: str):
    print("\n" + msg + "\n" + "-" * 50, flush=True)
    if TG_TOKEN and TG_CHAT:
        try:
            requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                          json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
        except Exception as e:
            print("Telegram error:", e)


def format_alert(sig, pick):
    arrow = "🟢 CALL" if sig.side == "CALL" else "🔴 PUT"
    lines = [
        f"{arrow}  {sig.symbol} @ {sig.price}",
        f"Setup: {', '.join(sig.reasons)}",
        f"Stop subyacente: {sig.stop} | Target: {sig.target} (2R)",
    ]
    if pick:
        lines += [
            "",
            f"Contrato: {sig.symbol} {pick.strike:g}{sig.side[0]} {pick.expiration} ({pick.dte}DTE)",
            f"Bid/Ask: {pick.bid}/{pick.ask} (spread {pick.spread_pct}%) | Mid {pick.mid}",
            f"Delta {pick.delta} | Theta {pick.theta_day_usd} $/día | IV {pick.iv}%",
            f"Breakeven al venc.: {pick.breakeven} (necesita {pick.breakeven_move_pct}%)",
        ]
        if pick.expected_move_pct:
            lines.append(f"Movimiento esperado por IV: ±{pick.expected_move_pct}%")
            if pick.breakeven_move_pct > pick.expected_move_pct * 0.8:
                lines.append("⚠️ Breakeven cerca/encima del movimiento esperado: prima cara")
        lines += [
            f"Tamaño: {pick.contracts} contrato(s) | Stop opción -{int(CONFIG['option_stop_pct']*100)}%"
            f" ≈ pérdida máx ${pick.max_loss_usd}",
        ]
        if pick.contracts == 0:
            one = pick.mid * 100 * CONFIG["option_stop_pct"]
            pct = one / CONFIG["account_size"] * 100
            lines.append(f"⚠️ 1 contrato arriesga ${one:.0f} = {pct:.1f}% de la cuenta "
                         f"(tu límite es {CONFIG['risk_per_trade_pct']*100:.1f}%). "
                         "Pasa o busca un ticker más barato.")
    else:
        lines.append("\nNo hay contrato que cumpla filtros (DTE/delta/spread). PASA.")
    if pick and pick.dte == 0:
        lines.append("⏱ 0DTE: si a las 12:00 pm NY no se ha movido a tu favor, sal. El theta se acelera.")
    lines.append("\nNo es recomendación. Revisa earnings y noticias antes de entrar.")
    return "\n".join(lines)


TG_OFFSET = {"v": None}


def handle_commands(state):
    """Comandos desde Telegram: /reporte, /estado, /ayuda (solo de tu chat)."""
    if not (TG_TOKEN and TG_CHAT):
        return
    try:
        params = {"timeout": 0}
        if TG_OFFSET["v"] is not None:
            params["offset"] = TG_OFFSET["v"]
        r = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
                         params=params, timeout=10).json()
    except Exception as e:
        print("Telegram poll error:", e)
        return
    for u in r.get("result", []):
        TG_OFFSET["v"] = u["update_id"] + 1
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(TG_CHAT):
            continue
        cmd = (msg.get("text") or "").strip().lower().split("@")[0]
        if cmd in ("/reporte", "/report"):
            send("📊 " + report())
        elif cmd == "/estado":
            send(f"🤖 Activo. Alertas hoy: {state.get('alerts_today', 0)}/"
                 f"{CONFIG['max_alerts_per_day']}. Mercado abierto: {state.get('open')}. "
                 f"Watchlist: {', '.join(CONFIG['watchlist'])}")
        elif cmd in ("/ayuda", "/start", "/help"):
            send("Comandos: /estado · /reporte · /ayuda")


# ------------------------------------------------------------ log / forward test
FIELDS = ["time", "symbol", "side", "price", "stop", "target", "reasons",
          "contract", "mid", "delta", "contracts", "outcome", "resolved_at"]


def log_signal(sig, pick):
    new = not SIGNALS_CSV.exists()
    with SIGNALS_CSV.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow({
            "time": sig.time, "symbol": sig.symbol, "side": sig.side, "price": sig.price,
            "stop": sig.stop, "target": sig.target, "reasons": "; ".join(sig.reasons),
            "contract": pick.occ_symbol if pick else "", "mid": pick.mid if pick else "",
            "delta": pick.delta if pick else "", "contracts": pick.contracts if pick else "",
            "outcome": "", "resolved_at": "",
        })


def update_outcomes(bars_by_sym):
    if not SIGNALS_CSV.exists():
        return
    rows = list(csv.DictReader(SIGNALS_CSV.open()))
    changed = False
    for r in rows:
        if r["outcome"] or r["symbol"] not in bars_by_sym:
            continue
        t = pd.Timestamp(r["time"])
        after = bars_by_sym[r["symbol"]]
        after = after[(after.index > t) & (after.index.date == t.date())]   # 0DTE: solo ese día
        sig = {"side": r["side"], "stop": float(r["stop"]), "target": float(r["target"])}
        res = resolve_outcome(sig, after)
        if not res and t.date() < datetime.now(NY).date():
            res = "CIERRE"                 # no tocó ni target ni stop: en 0DTE OTM casi siempre = pérdida
        if res:
            r["outcome"], r["resolved_at"] = res, datetime.now(NY).isoformat(timespec="minutes")
            changed = True
            send(f"{'✅' if res == 'TARGET' else '❌'} {r['symbol']} {r['side']} de {r['time'][:16]} → {res}")
    if changed:
        with SIGNALS_CSV.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)


def exit_watch(intraday, state):
    """Vigila las señales abiertas de hoy y avisa cuándo salir de la ola."""
    if not SIGNALS_CSV.exists():
        return
    today = datetime.now(NY).date()
    flags = state.setdefault("exit_flags", {})
    for r in csv.DictReader(SIGNALS_CSV.open()):
        if r["outcome"] or r["symbol"] not in intraday:
            continue
        t = pd.Timestamp(r["time"])
        if t.date() != today:
            continue
        msgs = exit_messages(r, add_indicators(intraday[r["symbol"]]), t,
                             flags.setdefault(r["time"] + r["symbol"], set()))
        for m in msgs:
            send(m)


def exit_messages(r, df, t, done: set):
    """Reglas de salida. `done` guarda qué avisos ya se mandaron (uno de cada uno)."""
    after = df[df.index > t]
    if after.empty:
        return []
    last = after.iloc[-1]
    call = r["side"] == "CALL"
    entry, stop = float(r["price"]), float(r["stop"])
    risk = abs(entry - stop) or 1e-9
    gain_r = ((last.close - entry) if call else (entry - last.close)) / risk
    best_r = max(((after.high - entry) if call else (entry - after.low)) / risk)
    tag = f"{r['symbol']} {r['side']} ({r['time'][11:16]} NY)"
    out = []

    def once(key, msg):
        if key not in done:
            done.add(key)
            out.append(msg)

    if best_r >= 1:
        once("1r", f"🌊 {tag}: va +1R. Toma la mitad de ganancia y mueve tu stop mental a la entrada.")
    lost_ema = last.close < last.ema9 if call else last.close > last.ema9
    if best_r >= 1 and lost_ema:
        once("ema", f"🚪 {tag}: la ola se está acabando (perdió la EMA9). Sal con lo que queda.")
    lost_vwap = last.close < last.vwap if call else last.close > last.vwap
    if best_r < 1 and lost_vwap:
        once("vwap", f"⚠️ {tag}: perdió el VWAP antes de despegar. La idea se está debilitando, considera salir.")
    if last.name.strftime("%H:%M") >= "12:00" and gain_r < 0.5:
        once("time", f"⏱ {tag}: son las 12 NY y no se ha movido a tu favor. En 0DTE, sal: el theta te está comiendo.")
    return out


def report() -> str:
    out = []
    print_ = out.append
    if not SIGNALS_CSV.exists():
        return "Todavía no hay señales."
    df = pd.read_csv(SIGNALS_CSV)
    done = df[df.outcome.isin(["TARGET", "STOP", "CIERRE"])]
    print_(f"Señales: {len(df)} | resueltas: {len(done)} | abiertas: {len(df) - len(done)}")
    if len(done):
        wr = (done.outcome == "TARGET").mean()
        rr = CONFIG["reward_risk"]
        exp_r = wr * rr - (1 - wr)
        print_(f"Win rate: {wr:.0%} | Expectativa: {exp_r:+.2f}R por trade (en subyacente)")
        print_(f"Stops: {(done.outcome == 'STOP').sum()} | Cierres sin llegar: {(done.outcome == 'CIERRE').sum()}")
        print_(f"Breakeven de win rate con {rr}R: {1 / (1 + rr):.0%}")
        print_(done.groupby(["symbol", "side"]).outcome.apply(
            lambda s: f"{(s == 'TARGET').mean():.0%} de {len(s)}").to_string())
        if len(done) < 50:
            print_("\n⚠️ Menos de 50 señales resueltas: la muestra no prueba nada todavía.")
    return "\n".join(out)


# ------------------------------------------------------------ loop
def in_window(now):
    hhmm = now.strftime("%H:%M")
    return CONFIG["start_time"] <= hhmm <= CONFIG["end_time"]


def scan(stock_c, opt_c, state):
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    syms = list(dict.fromkeys(CONFIG["watchlist"] + [CONFIG["market_symbol"]]))
    intraday = get_bars(stock_c, syms, TimeFrame(5, TimeFrameUnit.Minute), 5)
    intraday = {s: closed_only(d) for s, d in intraday.items()}

    today = date.today()
    if state.get("bias_day") != today:
        daily = get_bars(stock_c, syms, TimeFrame.Day, 60)
        state["bias"] = {s: daily_bias(d) for s, d in daily.items()}
        state["bias_day"] = today
        state["alerts_today"] = 0

    exit_watch(intraday, state)     # avisos de salida antes de marcar resultados
    update_outcomes(intraday)

    mkt = intraday.get(CONFIG["market_symbol"])
    regime = intraday_regime(add_indicators(mkt)) if mkt is not None and len(mkt) > 30 else "neutral"

    for sym in CONFIG["watchlist"]:
        if state["alerts_today"] >= CONFIG["max_alerts_per_day"]:
            break
        df = intraday.get(sym)
        if df is None or df.empty:
            continue
        last_bar = df.index[-1]
        if state["last_bar"].get(sym) == last_bar:
            continue                       # ya evaluamos esta vela
        state["last_bar"][sym] = last_bar
        if df.index[-1].date() != today:
            continue
        if datetime.now(NY).strftime("%H:%M") > CONFIG["last_entry_time"]:
            continue                       # ya no hay alertas nuevas, solo se resuelven las abiertas
        cd = state["cooldown"].get(sym)
        if cd and datetime.now(NY) < cd:
            continue
        reg = "neutral" if sym == CONFIG["market_symbol"] else regime
        sig = check_signal(sym, df, CONFIG, state["bias"].get(sym, "neutral"), reg)
        if not sig:
            continue
        try:
            chain = get_chain(opt_c, sym, sig.side, sig.price)
            pick = pick_contract(chain, sig.side, sig.price, CONFIG)
        except Exception as e:
            print("Error cadena", sym, e)
            pick = None
        send(format_alert(sig, pick))
        log_signal(sig, pick)
        state["cooldown"][sym] = datetime.now(NY) + timedelta(minutes=CONFIG["cooldown_min"])
        state["alerts_today"] += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--session", action="store_true",
                    help="una sesión de mercado y sale (para GitHub Actions)")
    a = ap.parse_args()
    if a.report:
        return print(report())

    autodetect_chat_id()
    stock_c, opt_c, trading_c = clients()
    if a.session:
        now = datetime.now(NY)
        # GitHub corre dos horarios (verano/invierno); solo sigue el que cae cerca de la apertura
        if not ("09:15" <= now.strftime("%H:%M") <= "10:45"):
            print("Fuera de la ventana de apertura (", now, "). Salgo.")
            return
        from alpaca.trading.requests import GetCalendarRequest
        cal = trading_c.get_calendar(GetCalendarRequest(start=now.date(), end=now.date()))
        if not cal:
            print("Hoy no hay mercado (festivo). Salgo.")
            return
    state = {"last_bar": {}, "cooldown": {}, "alerts_today": 0}
    send("🤖 Agente de opciones encendido. Watchlist: " + ", ".join(CONFIG["watchlist"]))
    summary_sent = None
    try:                            # ignora mensajes viejos al arrancar
        if TG_TOKEN:
            old = requests.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
                               params={"offset": -1}, timeout=10).json().get("result", [])
            if old:
                TG_OFFSET["v"] = old[-1]["update_id"] + 1
    except Exception:
        pass
    while True:
        clock = None
        try:
            handle_commands(state)
            clock = trading_c.get_clock()
            state["open"] = clock.is_open
            now = datetime.now(NY)
            if a.once or (clock.is_open and in_window(now)):
                scan(stock_c, opt_c, state)
            elif clock.is_open is False and summary_sent != now.date() and now.hour >= 16:
                summary_sent = now.date()
                send("📊 Resumen del día\n" + report())
        except Exception as e:
            print("Error en scan:", e, flush=True)
        if a.once:
            break
        if a.session and datetime.now(NY).strftime("%H:%M") > CONFIG["end_time"]:
            send("📊 Cierre de sesión\n" + report())
            break
        # con el mercado cerrado revisa menos seguido (ahorra CPU en el servidor),
        # pero igual responde comandos cada 30 s
        time.sleep(CONFIG["scan_every_sec"] if (clock and clock.is_open) else 30)


if __name__ == "__main__":
    main()
