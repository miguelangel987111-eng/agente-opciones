"""
Backtest de noticias: ¿las noticias de tu watchlist dan una ventaja para anticiparse?

  python news_backtest.py --days 180

Para cada titular de UNA empresa (no resúmenes de 20 tickers) se lee la dirección
probable (sube/baja) y se mide qué hizo el precio:
  - DURANTE el mercado: entrando 5 min después de la noticia en la dirección leída,
    cuánto se movió a 30 y 60 min. Separado por si el precio ya reaccionó o no.
  - DE NOCHE (antes de abrir): si el gap de apertura fue en la dirección leída y
    qué pasó de 9:35 a 10:30 (¿sigue la ola o se devuelve?).
Medido en % y en "unidades de movimiento normal" (ATR diario) para comparar acciones.
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import agent
import news
from backtest import fetch, session
from strategy import daily_atr

NY = agent.NY


def fetch_news(news_c, symbols, start, end):
    from alpaca.data.requests import NewsRequest
    items, seen = [], set()
    for sym in symbols:
        a = start
        while a < end:
            b = min(a + timedelta(days=30), end)
            for attempt in range(3):
                try:
                    res = news_c.get_news(NewsRequest(symbols=sym, start=a, end=b,
                                                      exclude_contentless=False))
                    rows = res.data.get("news", []) if hasattr(res, "data") else res.news
                    break
                except Exception as e:
                    print("reintento noticias", sym, e)
                    time.sleep(3)
                    rows = []
            for n in rows:
                if n.id in seen:
                    continue
                seen.add(n.id)
                items.append({"id": n.id, "headline": n.headline, "source": n.source,
                              "created_at": pd.Timestamp(n.created_at).tz_convert(NY),
                              "symbols": list(n.symbols or [])})
            a = b
        print(f"{sym}: {len(items)} noticias acumuladas")
    return items


def run(days):
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    stock_c, _, _ = agent.clients()
    news_c = agent.news_client()
    syms = agent.CONFIG["watchlist"]
    end = datetime.now(NY)
    start = end - timedelta(days=days)
    bars = {s: session(d) for s, d in fetch(stock_c, syms, TimeFrame(5, TimeFrameUnit.Minute), start).items()}
    daily = fetch(stock_c, syms, TimeFrame.Day, start - timedelta(days=40))
    items = fetch_news(news_c, syms, start, end)
    rows = []
    for it in items:
        mine = [s for s in it["symbols"] if s in syms]
        if not mine or len(it["symbols"]) > 3:
            continue
        direction, words = news.sentiment(it["headline"])
        score, _ = news.importance(it["headline"])
        if direction == 0:
            continue
        sym = mine[0]
        b, d = bars.get(sym), daily.get(sym)
        if b is None or d is None:
            continue
        t = it["created_at"]
        prior = d[d.index.date < t.date()]
        datr = daily_atr(prior)
        if not datr:
            continue
        hhmm = t.strftime("%H:%M")
        base = {"symbol": sym, "time": str(t), "dir": direction, "score": score, "words": words,
                "headline": it["headline"][:140]}
        if "09:35" <= hhmm <= "15:00":
            after = b[b.index >= t.floor("5min")]
            if len(after) < 13 or after.index[0].date() != t.date():
                continue
            p0 = float(after["open"].iloc[0])
            p5 = float(after["close"].iloc[0])                 # entras al cierre de la primera vela
            p30, p60 = float(after["close"].iloc[6]), float(after["close"].iloc[12])
            react = direction * (p5 - p0) / datr
            rows.append({**base, "tipo": "intradía",
                         "reaccion_5m": react,
                         "fwd30": direction * (p30 - p5) / datr,
                         "fwd60": direction * (p60 - p5) / datr})
        elif hhmm >= "16:00" or hhmm < "09:25":
            day = t.date() if hhmm < "09:25" else None
            if day is None:
                nxt = b[b.index.date > t.date()]
                if nxt.empty:
                    continue
                day = nxt.index[0].date()
            today = b[b.index.date == day]
            prev = b[b.index.date < day]
            if len(today) < 13 or prev.empty:
                continue
            pc = float(prev["close"].iloc[-1])
            op = float(today["open"].iloc[0])
            p935 = float(today["close"].iloc[0])
            p1030 = float(today["close"].iloc[12])
            rows.append({**base, "tipo": "noche",
                         "reaccion_5m": direction * (op - pc) / datr,      # gap a favor
                         "fwd30": direction * (float(today['close'].iloc[6]) - p935) / datr,
                         "fwd60": direction * (p1030 - p935) / datr})
    return pd.DataFrame(rows)


def summarize(t, days):
    L = [f"# Backtest de noticias ({days} días)", "",
         f"{len(t)} titulares de una sola empresa con dirección clara. Valores en unidades de "
         "movimiento normal del día (ATR). +0.10 = la acción se movió a tu favor un 10% de su "
         "movimiento diario normal. Entrada 5 min después de la noticia (o a las 9:35 si fue de noche).", ""]
    if t.empty:
        return "\n".join(L + ["(sin datos)"])
    dates = sorted(t.time.str[:10].unique())
    cut = dates[len(dates) // 2]

    def line(name, s):
        if len(s) == 0:
            return f"| {name} | 0 | | | | |"
        h1, h2 = s[s.time.str[:10] < cut], s[s.time.str[:10] >= cut]
        return (f"| {name} | {len(s)} | {s.fwd30.mean():+.3f} | {s.fwd60.mean():+.3f} | "
                f"{(s.fwd60 > 0).mean():.0%} | {h1.fwd60.mean():+.3f} / {h2.fwd60.mean():+.3f} |")

    L += ["| Grupo | Titulares | A favor 30 min | A favor 60 min | % a favor (60m) | Mitad 1 / Mitad 2 (60m) |",
          "|---|---|---|---|---|---|"]
    for tipo in ("intradía", "noche"):
        s = t[t.tipo == tipo]
        L.append(line(f"**{tipo}: todas**", s))
        for dname, dv in (("buenas (sube)", 1), ("malas (baja)", -1)):
            L.append(line(f"{tipo}: {dname}", s[s.dir == dv]))
        L.append(line(f"{tipo}: importantes (🔥)", s[s.score >= 3]))
        th = 0.05
        L.append(line(f"{tipo}: el precio YA reaccionó a favor", s[s.reaccion_5m > th]))
        L.append(line(f"{tipo}: el precio NO reaccionó todavía", s[s.reaccion_5m.abs() <= th]))
        L.append(line(f"{tipo}: el precio reaccionó AL REVÉS", s[s.reaccion_5m < -th]))
    return "\n".join(L)


def telegram(t, days):
    if t.empty:
        return "🧪 Backtest de noticias: sin datos."
    out = [f"🧪 Backtest de noticias ({days} días, {len(t)} titulares)",
           "Movimiento a favor 60 min después (en % del movimiento normal del día):"]
    for tipo in ("intradía", "noche"):
        s = t[t.tipo == tipo]
        for name, sub in ((f"{tipo}, ya reaccionó a favor", s[s.reaccion_5m > 0.05]),
                          (f"{tipo}, sin reacción aún", s[s.reaccion_5m.abs() <= 0.05]),
                          (f"{tipo}, reaccionó al revés", s[s.reaccion_5m < -0.05])):
            if len(sub):
                out.append(f"• {name}: {sub.fwd60.mean() * 100:+.1f}% · {(sub.fwd60 > 0).mean():.0%} a favor · {len(sub)}")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()
    t = run(a.days)
    t.to_csv("news_backtest_trades.csv", index=False)
    md = summarize(t, a.days)
    open("news_backtest_results.md", "w").write(md)
    print(md)
    agent.send(telegram(t, a.days))
