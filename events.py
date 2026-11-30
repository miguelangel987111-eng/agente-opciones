"""
Calendario de noticias fuertes (hora de Nueva York).

Fuentes oficiales para actualizarlo:
  - Empleo (payrolls) y CPI: https://www.bls.gov/schedule/
  - Fed (FOMC):              https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm

Cómo funciona en el agente:
  - Noticia ANTES de la apertura (8:30 am NY, como empleo o CPI): ese día el agente
    arranca más tarde (CONFIG["event_morning_start"]) para no meterte en el caos inicial.
  - Noticia DURANTE el mercado (2:00 pm NY, la Fed): no manda alertas nuevas desde
    CONFIG["event_block_before_min"] minutos antes, y te avisa que salgas de lo abierto.

Si la lista se queda corta (menos de 14 días hacia adelante), el agente te avisa por Telegram.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

# (fecha, hora NY, nombre)
EVENTS = [
    # ---- diciembre 2026
    ("2026-12-04", "08:30", "Empleo (payrolls) de noviembre"),
    ("2026-12-09", "14:00", "Decisión de la Fed (FOMC) y conferencia de prensa"),
    ("2026-12-10", "08:30", "Inflación CPI de noviembre"),
    ("2026-12-15", "08:30", "Inflación del productor (PPI) de noviembre"),
    # ---- 2027
    ("2027-01-08", "08:30", "Empleo (payrolls) de diciembre"),
    ("2027-01-13", "08:30", "Inflación CPI de diciembre"),
    ("2027-01-14", "08:30", "Inflación del productor (PPI) de diciembre"),
    ("2027-01-27", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-02-05", "08:30", "Empleo (payrolls) de enero"),
    ("2027-02-11", "08:30", "Inflación CPI de enero"),
    ("2027-03-05", "08:30", "Empleo (payrolls) de febrero"),
    ("2027-03-17", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-04-02", "08:30", "Empleo (payrolls) de marzo"),
    ("2027-04-13", "08:30", "Inflación CPI de marzo"),
    ("2027-04-28", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-06-09", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-07-28", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-09-15", "14:00", "Decisión de la Fed (FOMC)"),
    ("2027-11-17", "14:00", "Decisión de la Fed (FOMC)"),
]
# Nota: faltan fechas de empleo y CPI de mayo 2027 en adelante y el CPI de febrero 2027;
# agrégalas cuando el BLS las publique.

MARKET_OPEN = time(9, 30)


def _parse(e):
    d, t, name = e
    return date.fromisoformat(d), time.fromisoformat(t), name


def events_on(day: date) -> list:
    return [(t, n) for d, t, n in map(_parse, EVENTS) if d == day]


def premarket_events(day: date) -> list:
    """Noticias que salen antes de la apertura ese día."""
    return [(t, n) for t, n in events_on(day) if t < MARKET_OPEN]


def intraday_events(day: date) -> list:
    """Noticias que salen con el mercado abierto ese día."""
    return [(t, n) for t, n in events_on(day) if t >= MARKET_OPEN]


def blocked_by_event(now: datetime, block_before_min: int, block_after_min: int):
    """Si `now` (hora NY) cae en la ventana peligrosa de una noticia intradía,
    devuelve (hora, nombre). Si no, None."""
    for t, n in intraday_events(now.date()):
        ev = datetime.combine(now.date(), t, tzinfo=now.tzinfo)
        if ev - timedelta(minutes=block_before_min) <= now <= ev + timedelta(minutes=block_after_min):
            return t, n
    return None


def calendar_runs_out(today: date, days_ahead: int = 14) -> bool:
    last = max(date.fromisoformat(e[0]) for e in EVENTS)
    return last < today + timedelta(days=days_ahead)
