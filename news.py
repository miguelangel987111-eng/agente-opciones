"""
Noticias y rumores (feed gratis de Alpaca/Benzinga) para la watchlist.

Filosofía (acordada con Miguel): las noticias crean olas, pero la noticia AVISA y el
precio CONFIRMA. Este módulo nunca manda una entrada por sí solo: te dice qué pasó,
cómo reaccionó el precio y qué esperar. La entrada la sigue dando la estrategia.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

import pandas as pd

# Palabras que suelen mover una acción. Peso = qué tan fuerte suele ser.
KEYWORDS = {
    3: ["stake", "acquire", "acquisition", "buyout", "merger", "takeover", "to buy",
        "guidance", "raises outlook", "cuts outlook", "beats", "misses", "earnings",
        "fda", "halt", "bankruptcy", "default", "subpoena", "probe", "investigation",
        "sec charges", "export control", "ban", "sanction", "tariff",
        "government", "pentagon", "trump", "white house", "congress", "hearing",
        "ceo", "resign", "steps down", "fired", "appointed"],
    2: ["upgrade", "downgrade", "price target", "contract", "deal", "partnership",
        "agreement", "order", "customer", "layoffs", "buyback", "split", "offering",
        "lawsuit", "recall", "rumor", "report", "reportedly", "sources", "considering",
        "exclusive", "launch", "unveils"],
    1: ["analyst", "rating", "says", "plans", "expands"],
}


# Dirección probable del impacto (lectura simple por palabras; se mide en el backtest)
BULL = ["beats", "beat", "raises", "raised", "upgrade", "upgraded", "upgrades", "overweight", "outperform", "buy rating",
        "record", "surge", "soars", "jumps", "approval", "approved", "wins", "contract", "partnership",
        "stake", "acquire", "buyback", "boosts", "higher", "strong", "above estimates", "tops",
        "expands", "launches", "deal", "invest", "investment", "bullish", "rally"]
BEAR = ["misses", "miss", "cuts", "cut", "downgrade", "downgraded", "downgrades", "underweight", "underperform", "sell rating",
        "probe", "investigation", "lawsuit", "sued", "ban", "bans", "restrict", "restrictions",
        "resigns", "steps down", "recall", "layoffs", "falls", "drops", "plunges", "slumps", "tumbles",
        "lower", "weak", "below estimates", "warns", "warning", "delay", "delays", "halt", "default",
        "bankruptcy", "subpoena", "fraud", "bearish", "slashes", "concern", "fears"]


def sentiment(headline: str) -> tuple[int, str]:
    """+1 probable subida, -1 probable bajada, 0 no claro. Devuelve (dirección, palabras)."""
    h = headline.lower()
    b = [w for w in BULL if re.search(r"\b" + re.escape(w) + r"\b", h)]
    s = [w for w in BEAR if re.search(r"\b" + re.escape(w) + r"\b", h)]
    if len(b) > len(s):
        return 1, ", ".join(b)
    if len(s) > len(b):
        return -1, ", ".join(s)
    return 0, ""


def importance(headline: str) -> tuple[int, list]:
    h = headline.lower()
    score, tags = 0, []
    for w, words in KEYWORDS.items():
        for k in words:
            if re.search(r"\b" + re.escape(k) + r"\b", h):
                score = max(score, w)
                tags.append(k)
    return score, tags


def fetch(news_client, symbols: list, start: datetime, limit: int = 50) -> list:
    from alpaca.data.requests import NewsRequest
    req = NewsRequest(symbols=",".join(symbols), start=start, limit=limit,
                      sort="desc", exclude_contentless=False)
    res = news_client.get_news(req)
    items = res.data.get("news", []) if hasattr(res, "data") else res.news
    out = []
    for n in items:
        out.append({"id": n.id, "headline": n.headline, "source": n.source,
                    "created_at": pd.Timestamp(n.created_at), "symbols": list(n.symbols or []),
                    "url": n.url, "summary": n.summary})
    return out


def reaction(bars: Optional[pd.DataFrame], created_at: pd.Timestamp) -> Optional[dict]:
    """Cuánto se movió el precio desde la noticia y con cuánto volumen."""
    if bars is None or bars.empty:
        return None
    t = created_at.tz_convert(bars.index.tz)
    before = bars[bars.index <= t]
    after = bars[bars.index > t]
    if before.empty or after.empty:
        return None
    ref = float(before["close"].iloc[-1])
    last = float(after["close"].iloc[-1])
    vol_after = float(after["volume"].mean())
    vol_before = float(before["volume"].tail(20).mean()) or 1.0
    return {"move_pct": round((last - ref) / ref * 100, 2), "vol_ratio": round(vol_after / vol_before, 1),
            "ref": ref, "last": last}


def wave_read(r: Optional[dict]) -> str:
    """Lectura de surfista: ¿hay ola, y qué hacer?"""
    if r is None:
        return "Precio: todavía sin datos después de la noticia."
    m, v = r["move_pct"], r["vol_ratio"]
    head = f"Reacción: {m:+.1f}% desde la noticia, volumen {v:.1f}x lo normal."
    if abs(m) >= 1.0 and v >= 1.5:
        side = "CALL (sube)" if m > 0 else "PUT (baja)"
        return (head + f"\n🌊 Ola formándose → {side}. NO entres persiguiendo: espera la segunda ola "
                "(que respire, aguante el VWAP y vuelva a romper). Si se da, te llega la alerta con contrato.")
    if abs(m) >= 1.0:
        return head + "\n🌀 Se mueve pero sin volumen: ola débil, puede devolverse."
    return head + "\n😴 Sin ola todavía. Rumor sin reacción del precio = no hay operación."


def format_news(item: dict, sym: str, r: Optional[dict], local_time: str) -> str:
    score, _ = importance(item["headline"])
    stars = "🔥" if score >= 3 else "📰"
    return (f"{stars} {sym} · {local_time} CA · {item['source']}\n"
            f"«{item['headline']}»\n" + wave_read(r))
