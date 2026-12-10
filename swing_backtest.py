"""
Backtest de operaciones de VARIOS DÍAS (velas diarias). La velocidad no importa:
la señal sale al cierre y se entra a la APERTURA del día siguiente (como lo haría
Miguel a mano).

  python swing_backtest.py --years 6

Estrategias (todas con stop por ATR y salida definida, medidas en R):
  rsi2      Reversión en tendencia (Connors): sobre la media de 200 días y RSI(2) < 10
            -> compra; sale cuando cierra sobre la media de 5 días (máx 10 días).
            Espejo para puts bajo la media de 200 y RSI(2) > 90.
  retroceso Tendencia (media 50 > 200), el precio toca la EMA20 y rebota -> compra;
            stop 2 ATR, meta 3 ATR, máx 15 días. Espejo para puts.
  azar      Comparación: compra cada 10 días con las reglas del retroceso. Una
            estrategia solo vale si le gana a esto.
  ruptura   Cierra en máximo de 20 días sobre la media de 200 -> compra; stop 2 ATR,
            sale si cierra bajo el mínimo de 10 días (máx 30 días). Espejo para puts.

Salida: swing_results.md y swing_trades.csv.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import agent
from backtest import fetch

NY = agent.NY
EXTRA = ["DIA", "XLF", "XLE", "XLK", "SMH"]          # más índices/sectores para más muestras


def indicators(d: pd.DataFrame) -> pd.DataFrame:
    d = d.copy()
    c = d["close"]
    d["sma5"] = c.rolling(5).mean()
    d["sma50"] = c.rolling(50).mean()
    d["sma200"] = c.rolling(200).mean()
    d["ema20"] = c.ewm(span=20, adjust=False).mean()
    delta = c.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    d["rsi2"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    prev = c.shift(1)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - prev).abs(), (d["low"] - prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    d["hv20"] = np.log(c / c.shift(1)).rolling(20).std() * np.sqrt(252)
    d["hi20"] = d["high"].rolling(20).max().shift(1)
    d["lo20"] = d["low"].rolling(20).min().shift(1)
    d["lo10"] = d["low"].rolling(10).min().shift(1)
    d["hi10"] = d["high"].rolling(10).max().shift(1)
    return d


def signals(d: pd.DataFrame, i: int):
    """Señales al CIERRE de la vela i. Devuelve lista de (estrategia, lado)."""
    r, p = d.iloc[i], d.iloc[i - 1]
    out = []
    if np.isnan(r.sma200) or np.isnan(r.atr):
        return out
    if r.close > r.sma200 and r.rsi2 < 10:
        out.append(("rsi2", 1))
    if r.close < r.sma200 and r.rsi2 > 90:
        out.append(("rsi2", -1))
    if r.sma50 > r.sma200 and r.close > r.sma200 and r.low <= r.ema20 and r.close > r.ema20 and r.close > r.open:
        out.append(("retroceso", 1))
    if r.sma50 < r.sma200 and r.close < r.sma200 and r.high >= r.ema20 and r.close < r.ema20 and r.close < r.open:
        out.append(("retroceso", -1))
    # Comparación honesta: entrar al azar (cada 10 días) con las mismas reglas de salida.
    # Si una estrategia no le gana a esto, solo está montada en la subida normal del mercado.
    if i % 10 == 0:
        out.append(("azar", 1))
    if r.close > r.hi20 and r.close > r.sma200 and p.close <= p.hi20:
        out.append(("ruptura", 1))
    if r.close < r.lo20 and r.close < r.sma200 and p.close >= p.lo20:
        out.append(("ruptura", -1))
    return out


def simulate(d: pd.DataFrame, i: int, strat: str, side: int):
    """Entra a la apertura de i+1. Devuelve dict con R, días y salida, o None."""
    if i + 2 >= len(d):
        return None
    e = d.iloc[i + 1]
    entry = float(e.open)
    atr = float(d.iloc[i].atr)
    stop_mult = 2.5 if strat == "rsi2" else 2.0
    stop = entry - side * stop_mult * atr
    risk = abs(entry - stop)
    target = entry + side * 3 * atr if strat in ("retroceso", "azar") else None
    max_days = {"rsi2": 10, "retroceso": 15, "ruptura": 30, "azar": 15}[strat]
    for k in range(i + 1, min(i + 1 + max_days, len(d))):
        b = d.iloc[k]
        # stop primero (conservador)
        if (side == 1 and b.low <= stop) or (side == -1 and b.high >= stop):
            return {"R": -1.0, "dias": k - i, "salida": "STOP", "entry": entry, "exit": stop}
        if target is not None and ((side == 1 and b.high >= target) or (side == -1 and b.low <= target)):
            return {"R": 3 * atr / risk, "dias": k - i, "salida": "META", "entry": entry, "exit": target}
        if strat == "rsi2" and ((side == 1 and b.close > b.sma5) or (side == -1 and b.close < b.sma5)):
            return {"R": side * (b.close - entry) / risk, "dias": k - i, "salida": "REGLA", "entry": entry, "exit": b.close}
        if strat == "ruptura" and ((side == 1 and b.close < b.lo10) or (side == -1 and b.close > b.hi10)):
            return {"R": side * (b.close - entry) / risk, "dias": k - i, "salida": "REGLA", "entry": entry, "exit": b.close}
    last = d.iloc[min(i + max_days, len(d) - 1)]
    return {"R": side * (last.close - entry) / risk, "dias": max_days, "salida": "TIEMPO",
            "entry": entry, "exit": last.close}


def run(years: int) -> pd.DataFrame:
    from alpaca.data.timeframe import TimeFrame
    stock_c, _, _ = agent.clients()
    syms = list(dict.fromkeys(agent.CONFIG["watchlist"] + EXTRA))
    start = datetime.now(NY) - timedelta(days=365 * years + 300)
    data = fetch(stock_c, syms, TimeFrame.Day, start)
    rows = []
    for sym, raw in data.items():
        d = indicators(raw)
        busy = {}                                    # una operación abierta por estrategia y acción
        for i in range(201, len(d) - 2):
            for strat, side in signals(d, i):
                if busy.get(strat, -1) >= i:
                    continue
                res = simulate(d, i, strat, side)
                if not res:
                    continue
                busy[strat] = i + res["dias"]
                rows.append({"symbol": sym, "date": str(d.index[i].date()), "estrategia": strat,
                             "hv20": float(d.iloc[i].hv20),
                             "lado": "CALL" if side == 1 else "PUT", **res,
                             "indice": sym in ("SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "SMH")})
    return pd.DataFrame(rows)


from math import erf, exp, log, sqrt


def _N(x):
    return 0.5 * (1 + erf(x / sqrt(2)))


def bs_call(S, K, T, sigma, r=0.04):
    if T <= 0:
        return max(S - K, 0.0)
    d1 = (log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * sqrt(T))
    return S * _N(d1) - K * exp(-r * T) * _N(d1 - sigma * sqrt(T))


def option_pnl(t: pd.DataFrame, dte: int = 45, spread_otm: float = 0.05, cost: float = 0.04) -> pd.DataFrame:
    """Para cada operación CALL: rendimiento de un call ATM de `dte` días y de un spread
    (compra ATM, vende +spread_otm). Volatilidad implícita ≈ 1.1 × la histórica de 20 días.
    `cost` = lo que pierdes por el spread de compra/venta (4% del precio, ida y vuelta)."""
    out = []
    for r in t[t.lado == "CALL"].itertuples():
        S0, S1 = r.entry, r.exit
        iv = max(float(r.hv20) if r.hv20 == r.hv20 else 0.3, 0.12) * 1.1
        T0, T1 = dte / 365, max(dte - r.dias * 7 / 5, 0) / 365
        K1, K2 = round(S0, 0), round(S0 * (1 + spread_otm), 0)
        c0, c1 = bs_call(S0, K1, T0, iv), bs_call(S1, K1, T1, iv)
        s0 = c0 - bs_call(S0, K2, T0, iv)
        s1 = c1 - bs_call(S1, K2, T1, iv)
        out.append({"estrategia": r.estrategia, "date": r.date, "symbol": r.symbol,
                    "call_ret": c1 / c0 - 1 - cost, "spread_ret": s1 / s0 - 1 - 2 * cost if s0 > 0 else np.nan,
                    "call_cost": c0 * 100, "spread_cost": s0 * 100, "accion_ret": S1 / S0 - 1})
    return pd.DataFrame(out)


def summarize_options(o: pd.DataFrame) -> str:
    L = ["", "## Con opciones de 45 días (solo CALL, aproximado con Black-Scholes)", "",
         "Rendimiento promedio sobre lo que pagas por el contrato. Costo típico por contrato entre paréntesis.", "",
         "| Estrategia | Ops | Acción (promedio) | Call 45d | % calls ganadoras | Spread +5% | % spreads ganadores | Peor racha de pérdidas seguidas (spread) |",
         "|---|---|---|---|---|---|---|---|"]
    for s, g in o.groupby("estrategia"):
        losing = (g.spread_ret < 0).astype(int).values
        worst, cur = 0, 0
        for x in losing:
            cur = cur + 1 if x else 0
            worst = max(worst, cur)
        L.append(f"| {s} | {len(g)} | {g.accion_ret.mean():+.1%} | {g.call_ret.mean():+.0%} (${g.call_cost.median():.0f}) | "
                 f"{(g.call_ret > 0).mean():.0%} | {g.spread_ret.mean():+.0%} (${g.spread_cost.median():.0f}) | "
                 f"{(g.spread_ret > 0).mean():.0%} | {worst} |")
    return "\n".join(L)


HOLDS = {2: 7, 3: 7, 5: 14}          # días que aguantas -> días al vencimiento del boleto


def run_short_holds(years: int) -> pd.DataFrame:
    """Mismas señales CALL, pero saliendo a los 2, 3 o 5 días (o antes si toca el stop de 2 ATR).
    Para cada una: rendimiento de la acción, de un call ATM y de un spread +3% con vencimiento corto."""
    from alpaca.data.timeframe import TimeFrame
    stock_c, _, _ = agent.clients()
    syms = list(dict.fromkeys(agent.CONFIG["watchlist"] + EXTRA))
    start = datetime.now(NY) - timedelta(days=365 * years + 300)
    data = fetch(stock_c, syms, TimeFrame.Day, start)
    rows = []
    for sym, raw in data.items():
        d = indicators(raw)
        for i in range(201, len(d) - 7):
            sigs = [s for s, side in signals(d, i) if side == 1]
            if not sigs:
                continue
            e = d.iloc[i + 1]
            S0, atr = float(e.open), float(d.iloc[i].atr)
            stop = S0 - 2 * atr
            iv = max(float(d.iloc[i].hv20) if d.iloc[i].hv20 == d.iloc[i].hv20 else 0.3, 0.12) * 1.1
            for hold, dte in HOLDS.items():
                S1, days = None, hold
                for k in range(i + 1, i + 1 + hold):
                    if d.iloc[k].low <= stop:
                        S1, days = stop, k - i
                        break
                if S1 is None:
                    S1 = float(d.iloc[i + hold].close)
                T0, T1 = dte / 365, max(dte - days * 7 / 5, 0.5) / 365
                K1, K2 = round(S0, 0), round(S0 * 1.03, 0)
                c0, c1 = bs_call(S0, K1, T0, iv), bs_call(S1, K1, T1, iv)
                s0 = c0 - bs_call(S0, K2, T0, iv)
                s1 = c1 - bs_call(S1, K2, T1, iv)
                for strat in sigs:
                    rows.append({"symbol": sym, "date": str(d.index[i].date()), "estrategia": strat,
                                 "hold": hold, "accion_ret": S1 / S0 - 1,
                                 "call_ret": c1 / c0 - 1 - 0.06, "call_cost": c0 * 100,
                                 "spread_ret": (s1 / s0 - 1 - 0.10) if s0 > 0.05 else np.nan,
                                 "spread_cost": s0 * 100})
    return pd.DataFrame(rows)


def summarize_short(h: pd.DataFrame) -> str:
    L = ["", "## Operaciones CORTAS: salir a los 2, 3 o 5 días (solo CALL)", "",
         "Boletos de 7 días (para 2-3 días) y de 14 días (para 5 días). Incluye costo de entrar y salir.",
         "'Por $100 arriesgados' = cuánto ganarías en promedio por cada $100 que pones en el boleto.", "",
         "| Estrategia | Días | Ops | Acción prom. | Call: prom. | Call: % gana | Costo call | Spread: prom. | Spread: % gana | Costo spread | Mitad 1 / 2 (spread) |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    if h.empty:
        return "\n".join(L + ["(sin datos)"])
    dates = sorted(h.date.unique()); cut = dates[len(dates) // 2]
    for (s, hold), g in h.groupby(["estrategia", "hold"]):
        h1, h2 = g[g.date < cut], g[g.date >= cut]
        L.append(f"| {s} | {hold} | {len(g)} | {g.accion_ret.mean():+.2%} | {g.call_ret.mean():+.0%} | "
                 f"{(g.call_ret > 0).mean():.0%} | ${g.call_cost.median():.0f} | {g.spread_ret.mean():+.0%} | "
                 f"{(g.spread_ret > 0).mean():.0%} | ${g.spread_cost.median():.0f} | "
                 f"{h1.spread_ret.mean():+.0%} / {h2.spread_ret.mean():+.0%} |")
    return "\n".join(L)


def summarize(t: pd.DataFrame, years: int) -> str:
    L = [f"# Backtest de varios días ({years} años, velas diarias)", "",
         "Señal al cierre, entrada a la apertura del día siguiente. R = ganancia en unidades de riesgo.",
         "Expectativa positiva y estable en las dos mitades = ventaja real.", "",
         "| Estrategia | Lado | Ops | % ganadoras | Expectativa | Días prom. | Mitad 1 | Mitad 2 | Solo índices |",
         "|---|---|---|---|---|---|---|---|---|"]
    if t.empty:
        return "\n".join(L + ["(sin datos)"])
    dates = sorted(t.date.unique())
    cut = dates[len(dates) // 2]
    for (s, side), g in t.groupby(["estrategia", "lado"]):
        h1, h2, ix = g[g.date < cut], g[g.date >= cut], g[g.indice]
        L.append(f"| {s} | {side} | {len(g)} | {(g.R > 0).mean():.0%} | {g.R.mean():+.2f}R | "
                 f"{g.dias.mean():.1f} | {h1.R.mean():+.2f}R | {h2.R.mean():+.2f}R | "
                 f"{ix.R.mean():+.2f}R ({len(ix)}) |")
    L += ["", "## Por año (todas)", "", "| Año | Ops | Expectativa |", "|---|---|---|"]
    for y, g in t.groupby(t.date.str[:4]):
        L.append(f"| {y} | {len(g)} | {g.R.mean():+.2f}R |")
    return "\n".join(L)


def telegram(t: pd.DataFrame, years: int) -> str:
    if t.empty:
        return "🧪 Backtest de varios días: sin datos."
    lines = [f"🧪 Backtest de VARIOS DÍAS ({years} años, {len(t)} operaciones)"]
    for (s, side), g in t.groupby(["estrategia", "lado"]):
        e = g.R.mean()
        mark = "✅" if e > 0.1 else ("🟡" if e > 0 else "❌")
        lines.append(f"{mark} {s} {side}: {e:+.2f}R · {(g.R > 0).mean():.0%} gana · {len(g)} ops · {g.dias.mean():.0f} días")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, default=6)
    a = ap.parse_args()
    t = run(a.years)
    t.to_csv("swing_trades.csv", index=False)
    o = option_pnl(t)
    o.to_csv("swing_options.csv", index=False)
    h = run_short_holds(a.years)
    h.to_csv("swing_short.csv", index=False)
    md = summarize(t, a.years) + summarize_options(o) + summarize_short(h)
    open("swing_results.md", "w").write(md)
    print(md)
    agent.send(telegram(t, a.years))
