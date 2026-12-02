"""
Backtest: prueba cada técnica con meses de velas de 5 minutos reales (Alpaca).

  python backtest.py --days 180

Mide en el SUBYACENTE con la misma vara para todas: stop = 1R, meta = 2R.
TARGET = +2R, STOP = -1R, si no toca ninguno se cierra a las 3:55 pm NY al precio
del momento. Conservador: si en la misma vela toca stop y meta, cuenta STOP.

Salida: backtest_results.md (resumen) y backtest_trades.csv (cada operación).
No mide el precio real de la opción (no hay historial gratis de opciones); un
+2R en la acción suele ser bastante más en un boleto, y un -1R algo menos.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import agent
from strategy import (add_indicators, check_signal, daily_atr, daily_bias,
                      intraday_regime, resolve_outcome, stretch_check)
from setups import DETECTORS

NY = agent.NY
ENTRY_FROM, ENTRY_TO, EXIT_AT = "09:45", "13:30", "15:55"
COOLDOWN_BARS = 12                     # 60 min por técnica y acción
SETUPS = ["cruce", "retroceso"] + list(DETECTORS)


def fetch(stock_c, symbols, timeframe, start):
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.enums import DataFeed
    out = {}
    for sym in symbols:
        for attempt in range(3):
            try:
                df = stock_c.get_stock_bars(StockBarsRequest(
                    symbol_or_symbols=sym, timeframe=timeframe, start=start,
                    feed=DataFeed(agent.STOCK_FEED))).df
                break
            except Exception as e:
                print("reintento", sym, e)
                time.sleep(3)
        else:
            continue
        if df.empty:
            continue
        d = df.xs(sym, level=0).copy()
        d.index = pd.to_datetime(d.index).tz_convert(NY)
        out[sym] = d[["open", "high", "low", "close", "volume"]]
        print(f"{sym}: {len(d)} velas")
    return out


def session(df):
    t = df.index.strftime("%H:%M")
    return df[(t >= "09:30") & (t < "16:00")]


def run(days: int):
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    stock_c, _, _ = agent.clients()
    syms = list(dict.fromkeys(agent.CONFIG["watchlist"] + ["SPY"]))
    start = datetime.now(NY) - timedelta(days=days)
    intra = fetch(stock_c, syms, TimeFrame(5, TimeFrameUnit.Minute), start)
    daily = fetch(stock_c, syms, TimeFrame.Day, start - timedelta(days=60))
    intra = {s: session(d) for s, d in intra.items()}
    cfg = dict(agent.CONFIG)

    spy = add_indicators(intra["SPY"]) if "SPY" in intra else None
    spy_reg = {}
    if spy is not None:
        reg = np.where((spy.close > spy.vwap) & (spy.ema9 > spy.ema21), "bull",
                       np.where((spy.close < spy.vwap) & (spy.ema9 < spy.ema21), "bear", "neutral"))
        spy_reg = dict(zip(spy.index, reg))

    trades = []
    for sym in agent.CONFIG["watchlist"]:
        raw = intra.get(sym)
        if raw is None or len(raw) < 200:
            continue
        ind = add_indicators(raw)
        dly = daily.get(sym)
        dates = sorted(set(ind.index.date))
        raw_pos = {ts: k for k, ts in enumerate(raw.index)}
        for d in dates[1:]:
            prior = dly[dly.index.date < d] if dly is not None else None
            if prior is None or len(prior) < 22:
                continue
            bias, datr = daily_bias(prior), daily_atr(prior)
            ctx = {"pdh": float(prior["high"].iloc[-1]), "pdl": float(prior["low"].iloc[-1]),
                   "daily_atr": datr}
            day = ind[ind.index.date == d]
            if len(day) < 20:
                continue
            cool = {s: -99 for s in SETUPS}
            for i in range(len(day)):
                ts = day.index[i]
                hhmm = (ts + timedelta(minutes=5)).strftime("%H:%M")   # la vela cierra 5 min después
                if not (ENTRY_FROM <= hhmm <= ENTRY_TO):
                    continue
                reg = spy_reg.get(ts, "neutral") if sym != "SPY" else "neutral"
                for name in SETUPS:
                    if i - cool[name] < COOLDOWN_BARS:
                        continue
                    hit = None
                    if name in ("cruce", "retroceso"):
                        k = raw_pos[ts]
                        win = raw.iloc[max(0, k - 90):k + 1]
                        sig = check_signal(sym, win, dict(cfg, pullback_entries=(name == "retroceso")),
                                           bias, reg)
                        if sig and (("retroceso" in sig.reasons[0]) == (name == "retroceso")):
                            hit = (sig.side, sig.stop, sig.reasons[0])
                    else:
                        hit = DETECTORS[name](day, i, ctx)
                    if not hit:
                        continue
                    side, stop, why = hit
                    entry = float(day["close"].iloc[i])
                    risk = entry - stop if side == "CALL" else stop - entry
                    if risk <= 0.05 * float(day["atr"].iloc[i]):
                        continue
                    target = entry + 2 * risk if side == "CALL" else entry - 2 * risk
                    after = day.iloc[i + 1:]
                    after = after[(after.index + timedelta(minutes=5)).strftime("%H:%M") <= EXIT_AT]
                    out = resolve_outcome({"side": side, "stop": stop, "target": target}, after)
                    if out == "TARGET":
                        R = 2.0
                    elif out == "STOP":
                        R = -1.0
                    else:
                        last = float(after["close"].iloc[-1]) if len(after) else entry
                        R = ((last - entry) if side == "CALL" else (entry - last)) / risk
                        out = "CIERRE"
                    stretched = stretch_check(day.iloc[:i + 1], side, entry, target, datr, cfg) is not None
                    aligned = (side == "CALL" and reg != "bear") or (side == "PUT" and reg != "bull")
                    trades.append({"setup": name, "symbol": sym, "date": str(d), "time": hhmm,
                                   "side": side, "entry": round(entry, 2), "stop": round(stop, 2),
                                   "target": round(target, 2), "outcome": out, "R": round(R, 2),
                                   "estirado": stretched, "mercado_a_favor": aligned, "why": why})
                    cool[name] = i
        print(f"{sym}: listo ({len(trades)} operaciones acumuladas)")
    return pd.DataFrame(trades)


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"n": 0, "win": 0, "exp": 0, "tot": 0}
    return {"n": len(t), "win": (t.R > 0).mean(), "exp": t.R.mean(), "tot": t.R.sum()}


def summarize(t: pd.DataFrame, days: int) -> str:
    L = [f"# Backtest ({days} días, velas de 5 min, meta 2R / stop 1R)", "",
         f"Generado {datetime.now(NY):%Y-%m-%d %H:%M} NY. {len(t)} operaciones simuladas.", "",
         "Expectativa = R promedio por operación. Positiva = la técnica gana con el tiempo.",
         "Mitad 1 vs mitad 2: si gana en las dos, es más confiable (no es suerte de un periodo).", "",
         "| Técnica | Ops | % ganadoras | Expectativa | Mitad 1 | Mitad 2 | Sin estirado + mercado a favor |",
         "|---|---|---|---|---|---|---|"]
    if t.empty:
        return "\n".join(L + ["(sin operaciones)"])
    dates = sorted(t.date.unique())
    cut = dates[len(dates) // 2]
    for name in SETUPS:
        s = t[t.setup == name]
        a, h1, h2 = stats(s), stats(s[s.date < cut]), stats(s[s.date >= cut])
        f = stats(s[(~s.estirado) & (s.mercado_a_favor)])
        L.append(f"| {name} | {a['n']} | {a['win']:.0%} | {a['exp']:+.2f}R | {h1['exp']:+.2f}R | "
                 f"{h2['exp']:+.2f}R | {f['exp']:+.2f}R ({f['n']}) |")
    L += ["", "## Por acción (todas las técnicas filtradas)", "", "| Acción | Ops | Expectativa |", "|---|---|---|"]
    ok = t[(~t.estirado) & (t.mercado_a_favor)]
    for sym, g in ok.groupby("symbol"):
        L.append(f"| {sym} | {len(g)} | {g.R.mean():+.2f}R |")
    L += ["", "## Por hora de entrada (NY, filtradas)", "", "| Hora | Ops | Expectativa |", "|---|---|---|"]
    for h, g in ok.groupby(ok.time.str[:2]):
        L.append(f"| {h}:00 | {len(g)} | {g.R.mean():+.2f}R |")
    return "\n".join(L)


def telegram_summary(t: pd.DataFrame, days: int) -> str:
    if t.empty:
        return "🧪 Backtest: sin operaciones (¿faltaron datos?)."
    lines = [f"🧪 Backtest de {days} días ({len(t)} operaciones simuladas)",
             "Expectativa por operación (R) · filtrado sin estirado y con el mercado a favor:"]
    rows = []
    for name in SETUPS:
        s = t[(t.setup == name) & (~t.estirado) & (t.mercado_a_favor)]
        if len(s):
            rows.append((s.R.mean(), name, len(s), (s.R > 0).mean()))
    for exp, name, n, w in sorted(rows, reverse=True):
        mark = "🔍" if n < 30 else ("✅" if exp > 0.1 else ("🟡" if exp > 0 else "❌"))
        lines.append(f"{mark} {name}: {exp:+.2f}R · {w:.0%} gana · {n} ops")
    lines.append("🔍 = menos de 30 operaciones: muy pocas para confiar.")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()
    t0 = time.time()
    trades = run(a.days)
    trades.to_csv("backtest_trades.csv", index=False)
    md = summarize(trades, a.days)
    open("backtest_results.md", "w").write(md)
    print(md)
    agent.send(telegram_summary(trades, a.days))
    print(f"Listo en {time.time() - t0:.0f}s")
    sys.exit(0)
