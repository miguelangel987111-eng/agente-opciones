"""
Técnicas de libro, programadas como reglas que se pueden medir.

Cada detector mira la ÚLTIMA vela cerrada de hoy (fila i de un DataFrame del día
que ya tiene indicadores) y devuelve (lado, stop, motivo) o None. La meta siempre
es 2R para comparar todas con la misma vara.

  orb          Rango de apertura (primeros 15 min): rompe el techo/piso con volumen.
  falsa        Ruptura falsa: rompe un nivel (rango de apertura o máx/mín de ayer)
               y en 1-3 velas vuelve adentro -> atrapa a los que entraron tarde.
  agotamiento  Movimiento ya estirado + divergencia de RSI + vela de giro:
               avisa cuando una bajada (o subida) se está cansando.
  nivel        Toca el mínimo (máximo) de ayer y rebota sin romperlo.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

OR_BARS = 3          # 3 velas de 5 min = rango de los primeros 15 minutos


def _or(day: pd.DataFrame):
    first = day.iloc[:OR_BARS]
    return float(first["high"].max()), float(first["low"].min())


def orb(day: pd.DataFrame, i: int, ctx: dict) -> Optional[tuple]:
    if i < OR_BARS or day.index[i].strftime("%H:%M") > "11:30":
        return None
    hi, lo = _or(day)
    r, p = day.iloc[i], day.iloc[i - 1]
    vol_ok = r.vol_avg > 0 and r.volume >= 1.2 * r.vol_avg
    mid = (hi + lo) / 2
    prev = day.iloc[OR_BARS:i]
    if r.close > hi and p.close <= hi and vol_ok and r.close > r.vwap and not (prev["close"] > hi).any():
        return "CALL", mid, "rompió el rango de apertura hacia arriba"
    if r.close < lo and p.close >= lo and vol_ok and r.close < r.vwap and not (prev["close"] < lo).any():
        return "PUT", mid, "rompió el rango de apertura hacia abajo"
    return None


def falsa(day: pd.DataFrame, i: int, ctx: dict) -> Optional[tuple]:
    if i < OR_BARS + 1:
        return None
    hi, lo = _or(day)
    ups = [x for x in (hi, ctx.get("pdh")) if x]
    dns = [x for x in (lo, ctx.get("pdl")) if x]
    r = day.iloc[i]
    look = day.iloc[max(OR_BARS, i - 3):i]           # 1-3 velas anteriores
    if look.empty:
        return None
    tol = 0.05 * r.atr
    for lvl in ups:
        if look["high"].max() > lvl + tol and (look["close"] > lvl).any() and r.close < lvl and r.close < r.open:
            return "PUT", float(look["high"].max()) + 0.1 * r.atr, f"ruptura falsa arriba de {lvl:.2f}"
    for lvl in dns:
        if look["low"].min() < lvl - tol and (look["close"] < lvl).any() and r.close > lvl and r.close > r.open:
            return "CALL", float(look["low"].min()) - 0.1 * r.atr, f"ruptura falsa abajo de {lvl:.2f}"
    return None


def agotamiento(day: pd.DataFrame, i: int, ctx: dict) -> Optional[tuple]:
    datr = ctx.get("daily_atr")
    if i < 8 or not datr:
        return None
    r, p = day.iloc[i], day.iloc[i - 1]
    day_open = float(day["open"].iloc[0])
    look = day.iloc[max(0, i - 12):i - 1]            # buscar el extremo anterior
    if len(look) < 3:
        return None
    # bajada cansada -> CALL
    if (day_open - r.low) >= 0.8 * datr:
        j = look["low"].idxmin()
        prev_low, prev_rsi = float(look.loc[j, "low"]), float(look.loc[j, "rsi"])
        new_low = min(float(p.low), float(r.low))
        rsi_now = float(min(p.rsi, r.rsi))
        if new_low < prev_low and rsi_now > prev_rsi + 2 and r.close > p.high and r.close > r.open:
            return "CALL", new_low - 0.1 * r.atr, "bajada cansada: nuevo mínimo con RSI más alto y vela de giro"
    # subida cansada -> PUT
    if (r.high - day_open) >= 0.8 * datr:
        j = look["high"].idxmax()
        prev_high, prev_rsi = float(look.loc[j, "high"]), float(look.loc[j, "rsi"])
        new_high = max(float(p.high), float(r.high))
        rsi_now = float(max(p.rsi, r.rsi))
        if new_high > prev_high and rsi_now < prev_rsi - 2 and r.close < p.low and r.close < r.open:
            return "PUT", new_high + 0.1 * r.atr, "subida cansada: nuevo máximo con RSI más bajo y vela de giro"
    return None


def nivel(day: pd.DataFrame, i: int, ctx: dict) -> Optional[tuple]:
    pdh, pdl = ctx.get("pdh"), ctx.get("pdl")
    if i < OR_BARS or not pdh or not pdl:
        return None
    r = day.iloc[i]
    tol = 0.15 * r.atr
    if abs(r.low - pdl) <= tol and r.low >= pdl - tol and r.close > pdl and r.close > r.open \
            and (r.close - r.low) >= 0.6 * (r.high - r.low):
        return "CALL", min(r.low, pdl) - 0.15 * r.atr, f"rebotó en el mínimo de ayer ({pdl:.2f})"
    if abs(r.high - pdh) <= tol and r.high <= pdh + tol and r.close < pdh and r.close < r.open \
            and (r.high - r.close) >= 0.6 * (r.high - r.low):
        return "PUT", max(r.high, pdh) + 0.15 * r.atr, f"rechazó el máximo de ayer ({pdh:.2f})"
    return None


def giro(day: pd.DataFrame, i: int, ctx: dict) -> Optional[tuple]:
    """V confirmada: después de una bajada (subida) fuerte, deja de hacer mínimos
    (máximos) nuevos y rompe el techo (piso) de las últimas velas. Entra cerca del
    fondo, pero sin adivinarlo: espera 2-10 velas de confirmación."""
    datr = ctx.get("daily_atr")
    if i < 8 or not datr:
        return None
    r = day.iloc[i]
    win = day.iloc[max(0, i - 18):i + 1]
    vol_ok = r.vol_avg > 0 and r.volume >= 1.0 * r.vol_avg
    # V hacia arriba
    jlow = int(win["low"].values.argmin())
    bars_since = len(win) - 1 - jlow
    bottom = float(win["low"].iloc[jlow])
    top_before = float(day["high"].iloc[:i + 1 - bars_since].max())
    if 2 <= bars_since <= 10 and (top_before - bottom) >= 0.6 * datr:
        recent = day.iloc[i - 3:i]
        if (r.close > recent["high"].max() and r.close > r.ema9 and r.close > r.open
                and float(day["low"].iloc[i - bars_since + 1:i + 1].min()) > bottom and vol_ok):
            return "CALL", bottom - 0.1 * r.atr, "giro confirmado desde el mínimo (V)"
    # V hacia abajo
    jhigh = int(win["high"].values.argmax())
    bars_since = len(win) - 1 - jhigh
    peak = float(win["high"].iloc[jhigh])
    low_before = float(day["low"].iloc[:i + 1 - bars_since].min())
    if 2 <= bars_since <= 10 and (peak - low_before) >= 0.6 * datr:
        recent = day.iloc[i - 3:i]
        if (r.close < recent["low"].min() and r.close < r.ema9 and r.close < r.open
                and float(day["high"].iloc[i - bars_since + 1:i + 1].max()) < peak and vol_ok):
            return "PUT", peak + 0.1 * r.atr, "giro confirmado desde el máximo (V invertida)"
    return None


DETECTORS = {"orb": orb, "falsa": falsa, "agotamiento": agotamiento, "nivel": nivel, "giro": giro}
