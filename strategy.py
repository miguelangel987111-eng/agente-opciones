"""
Lógica de señales del agente. Sin red, sin APIs: solo pandas.
Se puede testear con datos sintéticos (ver test_strategy.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Optional

import numpy as np
import pandas as pd


# ---------------------------------------------------------------- indicadores
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """VWAP que se reinicia cada día (índice datetime en hora de NY)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    pv = (tp * df["volume"]).groupby(day).cumsum()
    vol = df["volume"].groupby(day).cumsum()
    return pv / vol.replace(0, np.nan)


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["ema9"] = ema(out["close"], 9)
    out["ema21"] = ema(out["close"], 21)
    out["vwap"] = session_vwap(out)
    out["rsi"] = rsi(out["close"])
    out["atr"] = atr(out)
    out["vol_avg"] = out["volume"].rolling(20).mean()
    return out


# ---------------------------------------------------------------- señales
@dataclass
class Signal:
    symbol: str
    side: str            # "CALL" o "PUT"
    time: str
    price: float
    stop: float          # stop en el subyacente
    target: float        # target en el subyacente (2R)
    reasons: list

    def to_dict(self):
        return asdict(self)


def daily_atr(daily: pd.DataFrame, n: int = 14) -> Optional[float]:
    """Cuánto se mueve normalmente la acción en un día (rango verdadero promedio)."""
    if daily is None or len(daily) < n + 1:
        return None
    prev = daily["close"].shift(1)
    tr = pd.concat([daily["high"] - daily["low"], (daily["high"] - prev).abs(),
                    (daily["low"] - prev).abs()], axis=1).max(axis=1)
    return float(tr.tail(n).mean())


def stretch_check(today_bars: pd.DataFrame, side: str, price: float, target: float,
                  atr: Optional[float], cfg: dict) -> Optional[str]:
    """¿Ya está estirado? Devuelve el motivo para NO entrar, o None si hay espacio."""
    if not atr or today_bars is None or today_bars.empty:
        return None
    day_open = float(today_bars["open"].iloc[0])
    used = (price - day_open) / atr if side == "CALL" else (day_open - price) / atr
    if used >= cfg.get("max_atr_used", 0.75):
        return (f"ya {'subió' if side == 'CALL' else 'bajó'} {used:.0%} de lo que normalmente "
                f"se mueve en un día (${atr:.2f}). Queda poco espacio y es fácil que se devuelva")
    room = atr * (1 - max(used, 0))
    need = abs(target - price)
    if need > room:
        return (f"para llegar a la meta (${target:.2f}) necesita moverse ${need:.2f}, más de lo que "
                f"le queda de su movimiento normal del día (${room:.2f})")
    return None


def daily_bias(daily: pd.DataFrame, n: int = 20) -> str:
    """'bull' si cierra sobre la EMA20 diaria y la EMA sube; 'bear' al revés."""
    if daily is None or len(daily) < n + 2:
        return "neutral"
    e = ema(daily["close"], n)
    last, prev = e.iloc[-1], e.iloc[-3]
    c = daily["close"].iloc[-1]
    if c > last and last > prev:
        return "bull"
    if c < last and last < prev:
        return "bear"
    return "neutral"


def intraday_regime(df: pd.DataFrame) -> str:
    """Régimen de SPY: sobre VWAP y EMA9>EMA21 = bull."""
    r = df.iloc[-1]
    if r.close > r.vwap and r.ema9 > r.ema21:
        return "bull"
    if r.close < r.vwap and r.ema9 < r.ema21:
        return "bear"
    return "neutral"


def check_signal(
    symbol: str,
    bars: pd.DataFrame,
    cfg: dict,
    bias: str = "neutral",
    market_regime: str = "neutral",
) -> Optional[Signal]:
    """
    Evalúa la última vela CERRADA. Devuelve Signal o None.

    CALL si TODO se cumple:
      - cruce EMA9 > EMA21 en las últimas `cross_lookback` velas
        o recuperó el VWAP en la última vela con EMA9 > EMA21
      - precio sobre VWAP
      - RSI entre rsi_call_min y rsi_call_max (momentum sin estar sobrecomprado)
      - volumen de la vela >= vol_mult * promedio 20
      - tendencia diaria no bajista (si require_daily_bias)
      - SPY no bajista (filtro de mercado)
    PUT es el espejo.
    """
    df = add_indicators(bars)
    if len(df) < 30:
        return None
    r, p = df.iloc[-1], df.iloc[-2]
    lb = cfg["cross_lookback"]
    window = df.iloc[-(lb + 1):]
    diff = (window["ema9"] - window["ema21"]).values
    crossed_up = bool((diff[:-1] <= 0).any() and diff[-1] > 0)
    crossed_dn = bool((diff[:-1] >= 0).any() and diff[-1] < 0)
    reclaim_vwap = p.close <= p.vwap and r.close > r.vwap
    lose_vwap = p.close >= p.vwap and r.close < r.vwap
    vol_ok = r.vol_avg > 0 and r.volume >= cfg["vol_mult"] * r.vol_avg
    ts = str(df.index[-1])

    def build(side, reasons):
        a = r.atr * cfg["atr_stop_mult"]
        if side == "CALL":
            stop = min(r.close - a, r.vwap - 0.1 * r.atr)
            risk = r.close - stop
            target = r.close + cfg["reward_risk"] * risk
        else:
            stop = max(r.close + a, r.vwap + 0.1 * r.atr)
            risk = stop - r.close
            target = r.close - cfg["reward_risk"] * risk
        return Signal(symbol, side, ts, round(r.close, 2), round(stop, 2),
                      round(target, 2), reasons)

    # ---- RETROCESO ("segunda ola"): la tendencia ya existe, el precio respira hasta la
    # EMA9/VWAP sin romper la EMA21, y la vela actual vuelve a empujar. Entra cerca del
    # soporte (stop corto, más espacio) en vez de perseguir el cruce.
    if cfg.get("pullback_entries", True) and len(df) >= 4:
        trend_up = bool((df["ema9"].iloc[-4:] > df["ema21"].iloc[-4:]).all())
        trend_dn = bool((df["ema9"].iloc[-4:] < df["ema21"].iloc[-4:]).all())
        tol = 0.15 * r.atr
        vol_pb = r.vol_avg > 0 and r.volume >= cfg.get("pullback_vol_mult", 1.0) * r.vol_avg
        touched_up = (p.low <= p.ema9 + tol or p.low <= p.vwap + tol) and p.close >= p.ema21
        touched_dn = (p.high >= p.ema9 - tol or p.high >= p.vwap - tol) and p.close <= p.ema21
        if (trend_up and touched_up and r.close > p.high and r.close > r.ema9 and r.close > r.vwap
                and cfg.get("rsi_pb_min", 45) <= r.rsi <= cfg.get("rsi_pb_max", 75) and vol_pb
                and not (cfg["require_daily_bias"] and bias == "bear") and market_regime != "bear"):
            stop = min(p.low, r.ema21) - 0.1 * r.atr
            risk = r.close - stop
            if risk > 0:
                return Signal(symbol, "CALL", ts, round(r.close, 2), round(stop, 2),
                              round(r.close + cfg["reward_risk"] * risk, 2),
                              ["retroceso a EMA9/VWAP y rebote", f"RSI {r.rsi:.0f}",
                               f"vol {r.volume / r.vol_avg:.1f}x", f"diario {bias}", f"SPY {market_regime}"])
        if (trend_dn and touched_dn and r.close < p.low and r.close < r.ema9 and r.close < r.vwap
                and 100 - cfg.get("rsi_pb_max", 75) <= r.rsi <= 100 - cfg.get("rsi_pb_min", 45) and vol_pb
                and not (cfg["require_daily_bias"] and bias == "bull") and market_regime != "bull"):
            stop = max(p.high, r.ema21) + 0.1 * r.atr
            risk = stop - r.close
            if risk > 0:
                return Signal(symbol, "PUT", ts, round(r.close, 2), round(stop, 2),
                              round(r.close - cfg["reward_risk"] * risk, 2),
                              ["retroceso a EMA9/VWAP y rechazo", f"RSI {r.rsi:.0f}",
                               f"vol {r.volume / r.vol_avg:.1f}x", f"diario {bias}", f"SPY {market_regime}"])

    if not cfg.get("cross_entries", True):
        return None                      # el backtest mostró que el cruce pierde

    # ---- CALL
    if (
        (crossed_up or (reclaim_vwap and r.ema9 > r.ema21))
        and r.close > r.vwap
        and cfg["rsi_call_min"] <= r.rsi <= cfg["rsi_call_max"]
        and vol_ok
        and not (cfg["require_daily_bias"] and bias == "bear")
        and market_regime != "bear"
    ):
        why = ["cruce EMA9>21" if crossed_up else "recuperó VWAP",
               f"RSI {r.rsi:.0f}", f"vol {r.volume / r.vol_avg:.1f}x",
               f"diario {bias}", f"SPY {market_regime}"]
        return build("CALL", why)

    # ---- PUT
    if (
        (crossed_dn or (lose_vwap and r.ema9 < r.ema21))
        and r.close < r.vwap
        and cfg["rsi_put_min"] <= r.rsi <= cfg["rsi_put_max"]
        and vol_ok
        and not (cfg["require_daily_bias"] and bias == "bull")
        and market_regime != "bull"
    ):
        why = ["cruce EMA9<21" if crossed_dn else "perdió VWAP",
               f"RSI {r.rsi:.0f}", f"vol {r.volume / r.vol_avg:.1f}x",
               f"diario {bias}", f"SPY {market_regime}"]
        return build("PUT", why)
    return None


# ---------------------------------------------------------------- contrato
def stop_pct_for(dte: int, cfg: dict) -> float:
    """Stop del boleto según el vencimiento: los de hoy se mueven más, los largos menos."""
    tiers = cfg.get("option_stop_by_dte")
    if not tiers:
        return cfg["option_stop_pct"]
    for max_dte, pct in tiers:
        if dte <= max_dte:
            return pct
    return tiers[-1][1]


def _hold_fraction(dte: int, hold_min: Optional[int] = None) -> float:
    """Qué fracción de un día de mercado vas a tener el boleto (la señal es de hoy).
    Con hold_min: lo que tardaría en llegar al target, sin pasar del cierre."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/New_York"))
    mins_left = max(30, (16 * 60) - (now.hour * 60 + now.minute))
    if hold_min:
        mins_left = min(mins_left, hold_min)
    return min(1.0, mins_left / 390)


@dataclass
class ContractPick:
    occ_symbol: str
    strike: float
    expiration: str
    dte: int
    bid: float
    ask: float
    mid: float
    spread_pct: float
    delta: Optional[float]
    theta_day_usd: Optional[float]
    iv: Optional[float]
    breakeven: float
    breakeven_move_pct: float
    expected_move_pct: Optional[float]
    contracts: int
    max_loss_usd: float
    stop_pct: float = 0.5
    est_reward_risk: Optional[float] = None    # cuánto ganaría el boleto si llega al target, en "R"
    better_but_expensive: Optional[str] = None  # la mejor opción que NO cabe en tu cuenta


def _score(c, mid, side, spot, move, cfg):
    """Ganancia estimada del boleto si la acción llega al target HOY, dividida
    por lo que arriesgas con el stop. Más alto = mejor negocio."""
    d, th, g = c.get("delta"), c.get("theta"), c.get("gamma")
    if d is None or move is None:
        return None
    hold = _hold_fraction(c["dte"], cfg.get("expected_hold_min", 90))
    gain = abs(d) * move + 0.5 * (g or 0) * move ** 2 - abs(th or 0) * hold
    risk = mid * stop_pct_for(c["dte"], cfg)
    return gain / risk if risk > 0 else None


def pick_contract(candidates: list, side: str, spot: float, cfg: dict,
                  move: Optional[float] = None) -> Optional[ContractPick]:
    """
    candidates: lista de dicts con
      occ_symbol, strike, expiration (date), dte, bid, ask, delta, theta, gamma, iv
    Filtra por DTE, delta y spread. Si se conoce `move` (distancia al target) y hay
    greeks, compara TODOS los vencimientos y escoge el de mejor ganancia/riesgo que
    quepa en tu presupuesto. Si no, el delta más cercano a target_delta.
    """
    tgt = cfg["target_delta"]
    budget = cfg["account_size"] * cfg["risk_per_trade_pct"]
    best, best_key = None, None
    expensive, expensive_key = None, None
    for c in candidates:
        bid, ask = c.get("bid") or 0, c.get("ask") or 0
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / 2
        spread_pct = (ask - bid) / mid
        if spread_pct > cfg["max_spread_pct"]:
            continue
        if not (cfg["dte_min"] <= c["dte"] <= cfg["dte_max"]):
            continue
        d = c.get("delta")
        if d is not None:
            ad = abs(d)
            if not (cfg["delta_min"] <= ad <= cfg["delta_max"]):
                continue
            dist = abs(ad - tgt)
        else:
            # sin greeks: usa moneyness como proxy (ATM / un poco ITM)
            m = (spot - c["strike"]) / spot if side == "CALL" else (c["strike"] - spot) / spot
            if not (-0.02 <= m <= 0.04):
                continue
            dist = abs(m - 0.01) * 10
        sc = _score(c, mid, side, spot, move, cfg)
        key = -sc if sc is not None else dist   # menor = mejor
        affordable = mid <= cfg["max_premium"] and \
            mid * 100 * stop_pct_for(c["dte"], cfg) <= budget
        if affordable:
            if best_key is None or key < best_key:
                best, best_key = (c, mid, spread_pct, sc), key
        elif sc is not None and (expensive_key is None or key < expensive_key):
            expensive, expensive_key = (c, mid, sc), key
    if not best:
        return None

    c, mid, spread_pct, sc = best
    be = c["strike"] + mid if side == "CALL" else c["strike"] - mid
    be_move = (be - spot) / spot if side == "CALL" else (spot - be) / spot
    iv = c.get("iv")
    # movimiento esperado hasta el vencimiento, en días de mercado (0DTE = lo que queda del día)
    days = _hold_fraction(0) if c["dte"] == 0 else c["dte"] * 5 / 7
    exp_move = iv * math.sqrt(days / 252) if iv else None
    stop_pct = stop_pct_for(c["dte"], cfg)
    loss_per = mid * 100 * stop_pct
    n = int(budget // loss_per) if loss_per > 0 else 0
    theta = c.get("theta")
    note = None
    if expensive and sc is not None and expensive[2] > sc * 1.2:
        ec, emid, esc = expensive
        note = (f"{ec['strike']:g} vence {str(ec['expiration'])[5:].replace('-', '/')} ({ec['dte']}d) "
                f"a ${emid:.2f} rendía mejor ({esc:.1f}R vs {sc:.1f}R) pero no cabe en tu riesgo")
    return ContractPick(
        occ_symbol=c["occ_symbol"], strike=c["strike"], expiration=str(c["expiration"]),
        dte=c["dte"], bid=round(c["bid"], 2), ask=round(c["ask"], 2), mid=round(mid, 2),
        spread_pct=round(spread_pct * 100, 1),
        delta=round(c["delta"], 2) if c.get("delta") is not None else None,
        theta_day_usd=round(theta * 100, 2) if theta is not None else None,
        iv=round(iv * 100, 1) if iv else None,
        breakeven=round(be, 2), breakeven_move_pct=round(be_move * 100, 2),
        expected_move_pct=round(exp_move * 100, 2) if exp_move else None,
        contracts=n, max_loss_usd=round(n * loss_per, 2), stop_pct=stop_pct,
        est_reward_risk=round(sc, 2) if sc is not None else None,
        better_but_expensive=note,
    )


def closest_unaffordable(candidates: list, side: str, spot: float, cfg: dict,
                         move: Optional[float] = None):
    """Cuando nada cabe: el contrato que habría escogido si tu riesgo fuera mayor.
    Devuelve dict con símbolo, strike, vencimiento, precio y cuánto arriesgarías, o None."""
    big = dict(cfg, max_premium=1e9, account_size=1e12)
    p = pick_contract(candidates, side, spot, big, move=move)
    if not p:
        return None
    return {"occ": p.occ_symbol, "strike": p.strike, "expiration": p.expiration, "dte": p.dte,
            "mid": p.mid, "stop_pct": p.stop_pct, "delta": p.delta,
            "risk_usd": round(p.mid * 100 * p.stop_pct, 2)}


# ---------------------------------------------------------------- forward test
def resolve_outcome(sig: dict, highs_lows_after: pd.DataFrame) -> Optional[str]:
    """¿Tocó primero target o stop? Conservador: si ambos en la misma vela => STOP."""
    for _, b in highs_lows_after.iterrows():
        if sig["side"] == "CALL":
            hit_stop, hit_tgt = b.low <= sig["stop"], b.high >= sig["target"]
        else:
            hit_stop, hit_tgt = b.high >= sig["stop"], b.low <= sig["target"]
        if hit_stop:
            return "STOP"
        if hit_tgt:
            return "TARGET"
    return None
