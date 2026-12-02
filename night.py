"""
Vigía nocturno de índices (futuros del S&P 500, Nasdaq 100 y Russell 2000).

  python night.py --minutos 340

Corre mientras el mercado normal está cerrado y avisa por Telegram cuando un índice
se mueve fuerte: rápido en la última hora, o pasa de ±1% / ±2% desde el cierre.
Datos: Yahoo Finance (gratis, ~10 min de retraso en futuros).

Solo AVISA. De noche no manda entradas: no hay una ventaja probada con datos y los
precios llegan con retraso. Sirve para que no te tome por sorpresa la apertura y para
revisar si tienes algo abierto.
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta

import pandas as pd

import agent

NY = agent.NY
INDICES = {
    "ES=F": ("S&P 500", 0.5),      # (nombre, % en 60 min para avisar de movimiento rápido)
    "NQ=F": ("Nasdaq 100", 0.7),
    "RTY=F": ("Russell 2000", 0.8),
}
LEVELS = (1.0, 2.0, 3.0)           # % desde el cierre de las 4 pm NY


def session_name(now: datetime) -> str:
    h = now.hour + now.minute / 60
    if 18 <= h or h < 3:
        return "Asia"
    if 3 <= h < 8.5:
        return "Europa"
    if 8.5 <= h < 9.5:
        return "pre-apertura de EE.UU."
    return "después del cierre de EE.UU."


def load(sym: str) -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(sym, period="5d", interval="5m", prepost=True, progress=False,
                     auto_adjust=False, multi_level_index=False)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna()
    df.index = pd.to_datetime(df.index).tz_convert(NY)
    return df


def ref_close(df: pd.DataFrame, now: datetime):
    """Precio de las 4:00 pm NY más reciente (el 'cierre' de referencia)."""
    t = df.index
    at4 = df[(t.strftime("%H:%M") >= "15:55") & (t.strftime("%H:%M") <= "16:00")]
    at4 = at4[at4.index <= now]
    return float(at4["close"].iloc[-1]) if len(at4) else None


def check(sym: str, df: pd.DataFrame, now: datetime, sent: set) -> list:
    if df.empty or len(df) < 13:
        return []
    name, fast = INDICES[sym]
    last = float(df["close"].iloc[-1])
    t_last = df.index[-1]
    if now - t_last > timedelta(minutes=45):           # mercado cerrado o sin datos nuevos
        return []
    hour_ago = df[df.index <= t_last - timedelta(minutes=60)]
    msgs = []
    if len(hour_ago):
        p60 = float(hour_ago["close"].iloc[-1])
        ch60 = (last / p60 - 1) * 100
        key = f"fast-{sym}-{t_last:%Y%m%d%H}"
        if abs(ch60) >= fast and key not in sent:
            sent.add(key)
            msgs.append(("rápido", name, ch60, last))
    rc = ref_close(df, now)
    if rc:
        ch = (last / rc - 1) * 100
        for lv in LEVELS:
            key = f"lvl-{sym}-{rc:.2f}-{'+' if ch > 0 else '-'}{lv}"
            if abs(ch) >= lv and key not in sent:
                sent.add(key)
                msgs.append(("nivel", name, ch, last))
    return msgs


def headline(news_c, since: datetime) -> str:
    try:
        import news
        items = news.fetch(news_c, ["SPY", "QQQ", "IWM"], since, limit=10)
        best = sorted(items, key=lambda x: -news.importance(x["headline"])[0])
        return best[0]["headline"][:140] if best else ""
    except Exception as e:
        print("Error noticias:", e)
        return ""


def fmt(kind, name, ch, last, now, head):
    arrow = "🟢 sube" if ch > 0 else "🔴 cae"
    if kind == "rápido":
        lead = f"🌙 {name} (futuros) {arrow} {abs(ch):.1f}% en la última hora → {last:,.2f}"
    else:
        lead = f"🌙 {name} (futuros) {arrow} {abs(ch):.1f}% desde el cierre de ayer → {last:,.2f}"
    ca = now.astimezone(agent.CA).strftime("%-I:%M %p").lower()
    lines = [lead, f"Sesión: {session_name(now)} · {ca} CA · datos con ~10 min de retraso"]
    if head:
        lines.append(f"Noticia reciente: «{head}»")
    lines.append("Solo aviso: de noche no hay entradas. Si tienes algo abierto, revisa. "
                 "Mañana la apertura puede venir con salto.")
    return "\n".join(lines)


def main(minutes: int):
    agent.autodetect_chat_id()
    news_c = None
    try:
        news_c = agent.news_client()
    except Exception as e:
        print("Sin cliente de noticias:", e)
    end = datetime.now(NY) + timedelta(minutes=minutes)
    sent: set = set()
    print(f"Vigía nocturno hasta {end:%H:%M} NY")
    while datetime.now(NY) < end:
        now = datetime.now(NY)
        if "09:30" <= now.strftime("%H:%M") < "16:00" and now.weekday() < 5:
            print("Mercado normal abierto: lo vigila el agente de día. Salgo.")
            break
        out = []
        for sym in INDICES:
            try:
                out += check(sym, load(sym), now, sent)
            except Exception as e:
                print("Error", sym, e)
        if out:
            head = headline(news_c, now - timedelta(minutes=90)) if news_c else ""
            for kind, name, ch, last in out[:3]:
                agent.send(fmt(kind, name, ch, last, now, head))
        time.sleep(300)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutos", type=int, default=340)
    main(ap.parse_args().minutos)
