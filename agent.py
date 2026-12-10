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
                      pick_contract, resolve_outcome, closest_unaffordable,
                      daily_atr, stretch_check)
import events
import news

NY = ZoneInfo("America/New_York")
HERE = Path(__file__).parent
SIGNALS_CSV = HERE / "signals.csv"

# ============================================================ CONFIG
CONFIG = {
    # Watchlist: líquidos, spreads estrechos. Ajusta a lo que tú operas.
    "watchlist": ["SPY", "QQQ", "AAPL", "NVDA", "TSLA", "AMD", "META", "MSFT", "AMZN", "CRWV", "INTC", "SNDK", "PLTR", "ANT", "IWM"],
    "market_symbol": "SPY",

    # Horario (hora NY). Evita los primeros 15 min y la última media hora.
    # Backtest de 6 meses (jun-dic 2026): la única ventaja consistente fue el RETROCESO
    # entre 10:00 y 11:00 NY (7-8 am CA): +0.33R por operación, positivo en las dos mitades.
    "start_time": "10:00",
    "end_time": "15:30",          # el robot sigue vigilando (resolver señales) hasta aquí
    "last_entry_time": "11:00",   # sin alertas nuevas después de las 11:00 NY (8:00 am CA)
    "scan_every_sec": 60,
    "cooldown_min": 60,          # no repetir señal del mismo ticker en 60 min

    # Señal
    "cross_lookback": 2,
    # Dic 10: en vivo, 3 de 3 señales operables perdieron (−$84). Entradas del día APAGADAS;
    # siguen noticias, vigía nocturno y briefs. Próximo: operaciones de varios días.
    "pullback_entries": False,
    "cross_entries": False,      # el cruce perdió en el backtest (-0.06R): apagado
    "stretch_filter": False,     # en el backtest el retroceso 'estirado' NO salió peor: apagado    # entradas en retroceso ("segunda ola"): menos tarde que el cruce
    "pullback_vol_mult": 1.0,
    "vol_mult": 1.3,
    "rsi_call_min": 52, "rsi_call_max": 70,
    "rsi_put_min": 30, "rsi_put_max": 48,
    "require_daily_bias": True,
    "atr_stop_mult": 1.2,
    "reward_risk": 2.0,

    # Contrato — estilo de Miguel: 0DTE (o lo más cercano), prima barata
    # Compara vencimientos de hoy hasta 30 días y escoge el que mejor paga por lo que arriesgas
    "dte_min": 0, "dte_max": 30,
    "delta_min": 0.20, "delta_max": 0.45, "target_delta": 0.30,
    "max_spread_pct": 0.10,
    "max_premium": 1.00,         # $ por acción (= $100 por contrato máximo)

    # Riesgo — cuenta de $1,000
    "account_size": 1000,
    "risk_per_trade_pct": 0.03,  # máx $30 de pérdida por trade
    "option_stop_pct": 0.50,     # stop por defecto
    # stop según días al vencimiento: (hasta N días, % de pérdida para salir)
    "option_stop_by_dte": [(0, 0.50), (7, 0.40), (30, 0.30)],
    "expected_hold_min": 90,     # para comparar fechas: cuánto tardaría en llegar al target
    "max_alerts_per_day": 4,
    "max_losses_per_day": 3,     # después de 3 pérdidas REALES (con contrato) no hay más alertas ese día
    "max_atr_used": 0.75,        # si ya recorrió 75% de su movimiento normal del día: está estirado, PASA

    # Noticias y rumores: avisan, no deciden. La entrada la confirma el precio.
    "news_every_sec": 120,       # cada 2 min revisa noticias de la watchlist
    "news_min_score": 2,         # importancia mínima (o que el precio ya se esté moviendo)
    "news_max_per_day": 15,

    # Regla A+: riesgo flexible, decidido en frío (no en el momento)
    "risk_a_plus_pct": 0.05,     # hasta 5% (= $50) en una operación A+
    "a_plus_min_rr": 2.0,        # A+ = el boleto gana al menos 2x lo que arriesgas si llega al target
    "a_plus_min_signals": 50,    # se activa cuando haya 50 señales medidas con el boleto...
                                 # ...y el total de esas señales vaya ganando

    # Noticias (ver events.py)
    "event_morning_start": "10:30",   # día de empleo/CPI: primera alerta a las 10:30 NY (7:30 CA)
    "event_block_before_min": 120,    # Fed a las 2 pm NY: nada nuevo desde 2 horas antes
    "event_block_after_min": 60,      # ...ni hasta 1 hora después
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


def news_client():
    from alpaca.data.historical.news import NewsClient
    return NewsClient(KEY, SECRET)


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
CA = ZoneInfo("America/Los_Angeles")


def ca(t) -> str:
    """Hora NY (datetime.time) -> texto en hora de California."""
    d = datetime.combine(date.today(), t, tzinfo=NY).astimezone(CA)
    return d.strftime("%-I:%M %p").lower()


def option_bids(opt_client, occs):
    """Precio al que podrías VENDER ahora (bid) de cada contrato. Conservador a propósito."""
    from alpaca.data.requests import OptionLatestQuoteRequest
    from alpaca.data.enums import OptionsFeed
    if not occs:
        return {}
    q = opt_client.get_option_latest_quote(
        OptionLatestQuoteRequest(symbol_or_symbols=list(occs), feed=OptionsFeed(OPT_FEED)))
    return {k: v.bid_price for k, v in q.items() if v is not None}


def intrinsic(occ: str, underlying_close: float) -> float:
    """Valor de un contrato vencido: lo que vale 'adentro' al cierre, o cero."""
    m = OCC.match(occ)
    strike = int(m.group(4)) / 1000
    if m.group(3) == "C":
        return max(0.0, underlying_close - strike)
    return max(0.0, strike - underlying_close)


def occ_expiration(occ: str) -> date:
    return datetime.strptime(OCC.match(occ).group(2), "%y%m%d").date()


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
            "gamma": g.gamma if g else None,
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


def format_alert(sig, pick, a_plus=None, near=None):
    emoji = "🟢" if sig.side == "CALL" else "🔴"
    if not pick:
        limit = CONFIG['account_size'] * CONFIG['risk_per_trade_pct']
        head = (f"{emoji} {sig.symbol} {sig.side} — PASA (no cabe en tu riesgo de ${limit:.0f})\n"
                f"Acción: ${sig.price:.2f} · meta ${sig.target:.2f} · stop ${sig.stop:.2f}")
        if near:
            exp = near["expiration"][5:].replace("-", "/")
            return (head + "\n"
                    f"El contrato que habría escogido: {sig.symbol} {exp} ${near['strike']:g} {sig.side} "
                    f"({near['dte']}d, delta {near['delta']})\n"
                    f"Cuesta ${near['mid']:.2f} = ${near['mid'] * 100:.0f} por contrato. "
                    f"Con su stop de -{near['stop_pct']:.0%} arriesgarías ${near['risk_usd']:.0f} "
                    f"(tu límite: ${limit:.0f}).\n"
                    "Anótala para ver en la tarde si la señal acertó.")
        return head + ("\nNingún contrato con spread y delta razonables (solo había boletos lejanos, "
                       "tipo lotería). Anótala para ver si la señal acertó.")
    return explicit_alert(sig, pick, a_plus)


DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


def human_exp(expiration: str, dte: int) -> str:
    d = date.fromisoformat(str(expiration)[:10])
    if dte == 0:
        return f"HOY {d.month}/{d.day}"
    return f"{DIAS[d.weekday()]} {d.month}/{d.day} ({dte} día{'s' if dte != 1 else ''})"


def readable(occ: str) -> str:
    """SPY261204C00600000 -> 'SPY CALL $600 vence 12/04'."""
    m = OCC.match(occ or "")
    if not m:
        return occ or "tu contrato"
    d = datetime.strptime(m.group(2), "%y%m%d")
    return (f"{m.group(1)} {'CALL' if m.group(3) == 'C' else 'PUT'} "
            f"${int(m.group(4)) / 1000:g} vence {d.month}/{d.day}")


def explicit_alert(sig, pick, a_plus=None):
    call = sig.side == "CALL"
    emoji = "🟢" if call else "🔴"
    n = max(pick.contracts, 1)
    entry = pick.mid
    max_pay = round(min(pick.ask, entry * 1.05), 2)
    stop_px = round(entry * (1 - pick.stop_pct), 2)
    tp_px = round(entry * 2, 2)
    risk = round((entry - stop_px) * 100 * n)
    exp = human_exp(pick.expiration, pick.dte)
    d = date.fromisoformat(str(pick.expiration)[:10])
    L = [
        f"{emoji} COMPRA — {sig.symbol} {sig.side} (apuesta a que {'SUBE' if call else 'BAJA'})",
        "━━━━━━━━━━━━━━",
        "📋 QUÉ COMPRAR",
        f"• {sig.symbol} · {sig.side} · strike ${pick.strike:g} · vence {exp}",
        f"• Cantidad: {n} contrato{'s' if n > 1 else ''}",
        f"• Orden LÍMITE a ${entry:.2f} (= ${entry * 100:.0f}). Si no se llena, súbela máximo a ${max_pay:.2f}. "
        "Más caro, NO entres.",
        f"💸 Si sale mal pierdes ~${risk}.",
        "",
        "🚪 CUÁNDO SALIR (lo primero que pase)",
        f"❌ STOP: vende si el contrato baja a ${stop_px:.2f}, o si {sig.symbol} "
        f"{'baja de' if call else 'sube de'} ${sig.stop:.2f}.",
        f"✅ GANANCIA: vende si el contrato llega a ${tp_px:.2f} (el doble), o si {sig.symbol} "
        f"llega a ${sig.target:.2f}.",
    ]
    if pick.dte == 0:
        L.append("⏱ TIEMPO: si a las 9:00 am (CA) no va a tu favor, vende. Nunca lo dejes vencer.")
    else:
        L.append("⏱ TIEMPO: vende HOY antes de las 12:45 pm (CA) aunque no haya tocado nada. "
                 "El agente no vigila de noche.")
    now_t = datetime.now(NY).time()
    for t, ev in events.intraday_events(datetime.now(NY).date()):
        if t > now_t:
            L.append(f"📰 HOY {ev} a las {ca(t)} (CA): vende ANTES de esa hora.")
    L += [
        "",
        "📱 EN ROBINHOOD",
        f"1. Busca {sig.symbol} → Trade → Trade Options.",
        f"2. Arriba: Buy y {'Call' if call else 'Put'}. Fecha: {d.month}/{d.day}.",
        f"3. Toca el strike ${pick.strike:g} → Limit order → ${entry:.2f} → {n} contrato → Review → enviar.",
        f"4. Apenas se llene: Sell → Stop limit → stop ${stop_px:.2f}, límite "
        f"${max(round(stop_px - 0.03, 2), 0.01):.2f} → Good till canceled.",
        "5. Cuando llegue la ganancia o el tiempo: cancela el stop y vende con orden límite.",
    ]
    if a_plus == "on":
        L.append(f"⭐ A+: cumple todo. Puedes arriesgar hasta "
                 f"${CONFIG['account_size'] * CONFIG['risk_a_plus_pct']:.0f}. Ni un dólar más.")
    elif a_plus and a_plus.startswith("locked"):
        L.append(f"⭐ Sería A+, pero se activa con {CONFIG['a_plus_min_signals']} señales medidas "
                 f"(van {a_plus.split(':')[1]}). Hoy: riesgo normal.")
    if pick.expected_move_pct and pick.breakeven_move_pct > pick.expected_move_pct * 0.8:
        L.append("⚠️ Contrato caro: necesita moverse más de lo normal. Si dudas, pasa.")
    if pick.better_but_expensive:
        L.append(f"💡 {pick.better_but_expensive}.")
    L += [
        "",
        f"ℹ️ Por qué: {', '.join(sig.reasons)}. {sig.symbol} en ${sig.price}.",
        f"Delta {pick.delta} · pierde ~${abs(pick.theta_day_usd or 0):.0f}/día por tiempo · spread {pick.spread_pct}%",
        "No es recomendación: la decisión es tuya.",
    ]
    return "\n".join(L)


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
          "contract", "mid", "delta", "contracts", "outcome", "resolved_at",
          "opt_exit", "opt_pnl_pct", "opt_pnl_usd", "opt_stop_pct"]
LOSSES = ("STOP", "STOP_OPCION")


def read_signals():
    """Lee signals.csv llenando columnas nuevas si el archivo es de una versión vieja."""
    if not SIGNALS_CSV.exists():
        return []
    rows = list(csv.DictReader(SIGNALS_CSV.open()))
    for r in rows:
        for k in FIELDS:
            r[k] = r.get(k) or ""
    return rows


def write_signals(rows):
    with SIGNALS_CSV.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def is_loss(r) -> bool:
    """Pérdida = el boleto perdió plata. Si no hay precio del boleto, usa el resultado de la acción."""
    if r.get("opt_pnl_pct") not in ("", None):
        return float(r["opt_pnl_pct"]) < 0
    return r.get("outcome") in LOSSES or r.get("outcome") == "CIERRE"


def a_plus_unlocked():
    """La flexibilidad se gana: 50+ señales medidas con el boleto y el total en ganancia."""
    done = [r for r in read_signals() if r.get("opt_pnl_usd") not in ("", None)]
    total = sum(float(r["opt_pnl_usd"]) for r in done)
    return len(done) >= CONFIG["a_plus_min_signals"] and total > 0, len(done), total


def is_a_plus(pick, today: date) -> bool:
    return (pick is not None and pick.est_reward_risk is not None
            and pick.est_reward_risk >= CONFIG["a_plus_min_rr"]
            and not events.events_on(today)
            and losses_today(today) == 0)


def losses_today(today: date) -> int:
    """Solo cuenta señales que se podían operar (con contrato). Las PASA no cuentan."""
    return sum(1 for r in read_signals()
               if r["outcome"] and r.get("contract") and r.get("mid")
               and pd.Timestamp(r["time"]).date() == today and is_loss(r))


def log_signal(sig, pick):
    rows = read_signals()
    rows.append({
            "time": sig.time, "symbol": sig.symbol, "side": sig.side, "price": sig.price,
            "stop": sig.stop, "target": sig.target, "reasons": "; ".join(sig.reasons),
            "contract": pick.occ_symbol if pick else "", "mid": pick.mid if pick else "",
            "delta": pick.delta if pick else "", "contracts": pick.contracts if pick else "",
            "outcome": "", "resolved_at": "",
            "opt_exit": "", "opt_pnl_pct": "", "opt_pnl_usd": "",
            "opt_stop_pct": pick.stop_pct if pick else "",
        })
    write_signals(rows)


def _close_option(r, exit_price):
    """Guarda cuánto ganó o perdió el BOLETO (no la acción)."""
    entry = float(r["mid"])
    n = max(int(float(r["contracts"] or 0)), 1)
    r["opt_exit"] = round(exit_price, 2)
    r["opt_pnl_pct"] = round((exit_price - entry) / entry * 100, 1) if entry > 0 else ""
    r["opt_pnl_usd"] = round((exit_price - entry) * 100 * n, 2)


def update_outcomes(bars_by_sym, opt_client=None):
    rows = read_signals()
    if not rows:
        return
    today = datetime.now(NY).date()
    open_today = [r for r in rows if not r["outcome"] and r["contract"] and r["mid"]
                  and pd.Timestamp(r["time"]).date() == today]
    bids = {}
    if opt_client and open_today:
        try:
            bids = option_bids(opt_client, {r["contract"] for r in open_today})
        except Exception as e:
            print("Error precio de opciones:", e)

    changed = False
    for r in rows:
        if r["outcome"] or r["symbol"] not in bars_by_sym:
            continue
        t = pd.Timestamp(r["time"])
        bars = bars_by_sym[r["symbol"]]
        after = bars[(bars.index > t) & (bars.index.date == t.date())]   # 0DTE: solo ese día
        sig = {"side": r["side"], "stop": float(r["stop"]), "target": float(r["target"])}
        res = resolve_outcome(sig, after)
        bid = bids.get(r["contract"])
        has_opt = bool(r["contract"] and r["mid"])
        # el boleto tocó tu stop de -50% antes que la acción tocara su stop
        if not res and bid is not None and has_opt and \
                bid <= float(r["mid"]) * (1 - float(r["opt_stop_pct"] or CONFIG["option_stop_pct"])):
            res = "STOP_OPCION"
        if not res and t.date() < today:
            res = "CIERRE"                 # no tocó ni target ni stop: en 0DTE OTM casi siempre = pérdida
        if not res:
            continue
        r["outcome"], r["resolved_at"] = res, datetime.now(NY).isoformat(timespec="minutes")
        if has_opt:
            day_bars = bars[bars.index.date == t.date()]
            if occ_expiration(r["contract"]) <= t.date() and t.date() < today and not day_bars.empty:
                _close_option(r, intrinsic(r["contract"], float(day_bars["close"].iloc[-1])))
            elif bid is not None:
                _close_option(r, bid)
        changed = True
        money = (f" · boleto {float(r['opt_pnl_pct']):+.0f}% ({float(r['opt_pnl_usd']):+.0f} $)"
                 if r["opt_pnl_pct"] != "" else "")
        good = not is_loss(r)
        send(f"{'✅' if good else '❌'} {r['symbol']} {r['side']} de {r['time'][:16]} → {res}{money}")
    if changed:
        write_signals(rows)


def exit_watch(intraday, state):
    """Vigila las señales abiertas de hoy y avisa cuándo salir de la ola."""
    if not SIGNALS_CSV.exists():
        return
    today = datetime.now(NY).date()
    flags = state.setdefault("exit_flags", {})
    for r in read_signals():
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
    tu = readable(r.get("contract", ""))
    mid = float(r["mid"]) if r.get("mid") else None
    out = []

    def once(key, msg):
        if key not in done:
            done.add(key)
            out.append(msg)

    if best_r >= 1:
        be = f" a ${mid:.2f} (lo que pagaste)" if mid else " a lo que pagaste"
        once("1r", f"🌊 {tag}: va bien (+1R). En Robinhood cambia tu stop de {tu}{be}. "
                   "Así ya no puedes perder. Si tienes 2+ contratos, vende la mitad.")
    lost_ema = last.close < last.ema9 if call else last.close > last.ema9
    if best_r >= 1 and lost_ema:
        once("ema", f"🚪 VENDE AHORA {tu} — {tag}: la ola se acabó. Cancela el stop y vende con orden límite.")
    lost_vwap = last.close < last.vwap if call else last.close > last.vwap
    if best_r < 1 and lost_vwap:
        once("vwap", f"⚠️ {tag}: la idea se está debilitando (perdió el precio promedio del día). "
                     f"Si {tu} ya bajó, vende ahora. Si está cerca de lo que pagaste, tu stop te protege.")
    # regla del tiempo: después de las 12 NY y con al menos 1 hora dentro sin moverse a favor
    if last.name.strftime("%H:%M") >= "12:00" and gain_r < 0.5 and \
            (last.name - t) >= pd.Timedelta(minutes=60):
        once("time", f"⏱ VENDE {tu} — {tag}: ya pasó más de una hora sin moverse a favor. "
                     "El tiempo le está comiendo valor. Cancela el stop y vende.")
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
        opt = done[pd.to_numeric(done.get("opt_pnl_pct"), errors="coerce").notna()] \
            if "opt_pnl_pct" in done else done.iloc[0:0]
        if len(opt):
            pnl = pd.to_numeric(opt.opt_pnl_pct)
            usd = pd.to_numeric(opt.opt_pnl_usd)
            print_(f"\n💵 Con el precio real del boleto ({len(opt)} señales):")
            print_(f"Ganadoras: {(pnl > 0).mean():.0%} | promedio {pnl.mean():+.0f}% por boleto")
            print_(f"Total si las hubieras tomado todas: {usd.sum():+.0f} $")
            print_("(Precios aproximados del feed gratis; la verdad final es tu historial de Robinhood.)")
        if "reasons" in done:
            kind = done["reasons"].fillna("").str.contains("retroceso").map(
                {True: "retroceso", False: "cruce"})
            for k in ("retroceso", "cruce"):
                sub = done[kind == k]
                if len(sub):
                    w = (~sub.outcome.isin(["STOP", "STOP_OPCION", "CIERRE"])).mean()
                    print_(f"{'🌊' if k == 'retroceso' else '✂️'} {k}: {len(sub)} señales, "
                           f"{w:.0%} llegaron a la meta")
        if len(done) < 50:
            print_("\n⚠️ Menos de 50 señales resueltas: la muestra no prueba nada todavía.")
    return "\n".join(out)


# ------------------------------------------------------------ loop
def in_window(now):
    hhmm = now.strftime("%H:%M")
    return CONFIG["start_time"] <= hhmm <= CONFIG["end_time"]


def event_notices(now, state):
    """Avisos de noticias: una vez al día al arrancar, y antes de la Fed."""
    today = now.date()
    if state.get("event_notice_day") != today:
        state["event_notice_day"] = today
        pre, intra = events.premarket_events(today), events.intraday_events(today)
        for t, n in pre:
            h, m = map(int, CONFIG["event_morning_start"].split(":"))
            send(f"📰 Hoy salió {n} a las {ca(t)} (hora CA). Día movido: no mando alertas "
                 f"antes de las {ca(datetime.min.replace(hour=h, minute=m).time())} (hora CA).")
        for t, n in intra:
            send(f"📰 HOY: {n} a las {ca(t)} (hora CA). No mando alertas nuevas desde "
                 f"{CONFIG['event_block_before_min'] // 60} h antes, y te aviso para que salgas.")
        if events.calendar_runs_out(today):
            send("⚠️ El calendario de noticias (events.py) se está quedando sin fechas. "
                 "Hay que agregar las próximas.")
    for t, n in events.intraday_events(today):
        ev = datetime.combine(today, t, tzinfo=NY)
        warn = ev - timedelta(minutes=30)
        key = f"warn-{today}-{t}"
        if warn <= now < ev and key not in state.setdefault("sent", set()):
            state["sent"].add(key)
            send(f"🚨 En 30 min sale {n} ({ca(t)} hora CA). Si tienes un boleto abierto, "
                 "SAL AHORA. Con la noticia el precio puede saltar para cualquier lado.")


def news_watch(news_c, stock_c, state, now=None):
    """Noticias nuevas de la watchlist + cómo reaccionó el precio (lectura de ola)."""
    now = now or datetime.now(NY)
    last = state.get("news_checked")
    if last and (now - last).total_seconds() < CONFIG["news_every_sec"]:
        return
    since = state.get("news_since") or (now - timedelta(minutes=20))
    state["news_checked"], state["news_since"] = now, now
    seen = state.setdefault("news_seen", set())
    if state.get("news_sent", 0) >= CONFIG["news_max_per_day"]:
        return
    try:
        items = news.fetch(news_c, CONFIG["watchlist"], since - timedelta(minutes=2))
    except Exception as e:
        print("Error noticias:", e)
        return
    for it in sorted(items, key=lambda x: x["created_at"]):
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        syms = [x for x in it["symbols"] if x in CONFIG["watchlist"]]
        if not syms or len(it["symbols"]) > 6:      # notas genéricas de 20 tickers = ruido
            continue
        sym = syms[0]
        score, _ = news.importance(it["headline"])
        try:
            from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
            bars = get_bars(stock_c, [sym], TimeFrame(1, TimeFrameUnit.Minute), 1).get(sym)
        except Exception as e:
            print("Error barras noticia", sym, e)
            bars = None
        r = news.reaction(bars, it["created_at"])
        moving = r is not None and abs(r["move_pct"]) >= 1.0
        if score < CONFIG["news_min_score"] and not moving:
            continue
        t_local = it["created_at"].tz_convert(CA).strftime("%-I:%M %p").lower()
        send(news.format_news(it, sym, r, t_local))
        state["news_sent"] = state.get("news_sent", 0) + 1
        if state["news_sent"] >= CONFIG["news_max_per_day"]:
            break


def premarket_digest(stock_c, news_c):
    """Antes de abrir: qué pasó de noche con tu watchlist (noticia + cuánto se mueve)."""
    from alpaca.data.requests import StockSnapshotRequest
    from alpaca.data.enums import DataFeed
    now = datetime.now(NY)
    snaps = stock_c.get_stock_snapshot(StockSnapshotRequest(
        symbol_or_symbols=CONFIG["watchlist"], feed=DataFeed(STOCK_FEED)))
    moves = {}
    for sym, sn in snaps.items():
        try:
            day = sn.daily_bar
            ref = day.close if pd.Timestamp(day.timestamp).tz_convert(NY).date() < now.date() \
                else sn.previous_daily_bar.close
            moves[sym] = (sn.latest_trade.price / ref - 1) * 100
        except Exception:
            pass
    try:
        items = news.fetch(news_c, CONFIG["watchlist"], now - timedelta(hours=17), limit=50)
    except Exception as e:
        print("Error noticias:", e)
        items = []
    best = {}
    for it in items:
        syms = [x for x in it["symbols"] if x in CONFIG["watchlist"]]
        if not syms or len(it["symbols"]) > 6:
            continue
        sc, _ = news.importance(it["headline"])
        for sym in syms:
            if sym not in best or sc > best[sym][0]:
                best[sym] = (sc, it)
    lines = []
    for sym in sorted(moves, key=lambda x: -abs(moves[x])):
        m = moves[sym]
        sc, it = best.get(sym, (0, None))
        if abs(m) < 1.5 and sc < 3:
            continue
        flame = "🔥" if sc >= 3 else ("📰" if it else "")
        head = f" {flame} «{it['headline'][:110]}»" if it else " (sin noticia clara: ojo)"
        lines.append(f"{'🟢' if m > 0 else '🔴'} {sym} {m:+.1f}% antes de abrir{head}")
    if not lines:
        lines = ["Noche tranquila en tu watchlist: nada se mueve más de 1.5% ni hay noticias fuertes."]
    send("🌅 Noticias de la noche (antes de abrir)\n" + "\n".join(lines[:10]) +
         "\n\nRegla de surfista: esas olas se formaron de noche. No entres en la apertura; "
         "deja pasar 30 min y espera la segunda ola (el agente te avisa).")


def scan(stock_c, opt_c, state):
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    syms = list(dict.fromkeys(CONFIG["watchlist"] + [CONFIG["market_symbol"]]))
    intraday = get_bars(stock_c, syms, TimeFrame(5, TimeFrameUnit.Minute), 5)
    intraday = {s: closed_only(d) for s, d in intraday.items()}

    today = date.today()
    if state.get("bias_day") != today:
        daily = get_bars(stock_c, syms, TimeFrame.Day, 60)
        state["bias"] = {s: daily_bias(d) for s, d in daily.items()}
        state["atr"] = {s: daily_atr(d) for s, d in daily.items()}
        state["bias_day"] = today
        state["alerts_today"] = 0

    exit_watch(intraday, state)     # avisos de salida antes de marcar resultados
    update_outcomes(intraday, opt_c)
    now = datetime.now(NY)
    event_notices(now, state)

    # ---- freno: después de N pérdidas hoy, no más alertas
    if losses_today(today) >= CONFIG["max_losses_per_day"]:
        if state.get("loss_stop_day") != today:
            state["loss_stop_day"] = today
            send(f"🛑 Ya van {CONFIG['max_losses_per_day']} pérdidas hoy. No mando más alertas "
                 "hasta mañana. Cierra la app y no persigas el mercado.")
        return

    # ---- noticias: no alertas nuevas en la ventana peligrosa
    start = CONFIG["start_time"]
    if events.premarket_events(today):
        start = max(start, CONFIG["event_morning_start"])
    if now.strftime("%H:%M") < start:
        return
    if events.blocked_by_event(now, CONFIG["event_block_before_min"], CONFIG["event_block_after_min"]):
        return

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
        why = stretch_check(df[df.index.date == today], sig.side, sig.price, sig.target,
                            state.get("atr", {}).get(sym), CONFIG) if CONFIG.get("stretch_filter") else None
        if why:
            state["cooldown"][sym] = datetime.now(NY) + timedelta(minutes=CONFIG["cooldown_min"])
            send(f"⏸ {sym} {sig.side} — había señal, pero {why}. PASA, no persigas.")
            continue
        chain = []
        try:
            chain = get_chain(opt_c, sym, sig.side, sig.price)
            move = abs(sig.target - sig.price)
            pick = pick_contract(chain, sig.side, sig.price, CONFIG, move=move)
            a_plus = None
            if is_a_plus(pick, today):
                unlocked, n, _ = a_plus_unlocked()
                if unlocked:
                    big = dict(CONFIG, risk_per_trade_pct=CONFIG["risk_a_plus_pct"])
                    pick2 = pick_contract(chain, sig.side, sig.price, big, move=move)
                    if is_a_plus(pick2, today):
                        pick = pick2
                    a_plus = "on"
                else:
                    a_plus = f"locked:{n}"
        except Exception as e:
            print("Error cadena", sym, e)
            pick, a_plus, chain = None, None, []
        near = None
        if not pick and chain:
            try:
                near = closest_unaffordable(chain, sig.side, sig.price, CONFIG,
                                            move=abs(sig.target - sig.price))
            except Exception as e:
                print("Error contrato cercano", sym, e)
        send(format_alert(sig, pick, a_plus, near))
        log_signal(sig, pick)
        state["cooldown"][sym] = datetime.now(NY) + timedelta(minutes=CONFIG["cooldown_min"])
        state["alerts_today"] += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--session", action="store_true",
                    help="una sesión de mercado y sale (para GitHub Actions)")
    ap.add_argument("--premarket", action="store_true",
                    help="resumen de noticias de la noche antes de abrir y sale")
    a = ap.parse_args()
    if a.report:
        return print(report())

    autodetect_chat_id()
    stock_c, opt_c, trading_c = clients()
    news_c = news_client()
    if a.premarket:
        now = datetime.now(NY)
        if not ("08:00" <= now.strftime("%H:%M") <= "09:28"):
            return print("Fuera de la ventana premarket (", now, "). Salgo.")
        from alpaca.trading.requests import GetCalendarRequest
        if not trading_c.get_calendar(GetCalendarRequest(start=now.date(), end=now.date())):
            return print("Hoy no hay mercado (festivo). Salgo.")
        return premarket_digest(stock_c, news_c)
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
            if clock.is_open and not a.once:
                news_watch(news_c, stock_c, state, now)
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
