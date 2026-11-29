"""Pruebas sin internet: python test_strategy.py"""
from datetime import date, timedelta
import numpy as np
import pandas as pd

from agent import CONFIG as _C
CONFIG = dict(_C, dte_min=7, dte_max=21, delta_min=0.45, delta_max=0.65, target_delta=0.55,
              max_premium=15.0, account_size=5000, risk_per_trade_pct=0.015, option_stop_pct=0.40)
from strategy import check_signal, pick_contract, resolve_outcome, daily_bias


def zig(path, amp=0.12):
    return [x + (amp if i % 2 else -amp) for i, x in enumerate(path)]


def first_signal(path, bias, regime, vol=True):
    """Recorre la serie vela por vela como lo haría el agente en vivo."""
    for n in range(30, len(path) + 1):
        s = check_signal("TEST", make_bars(path[:n], vol), CONFIG, bias, regime)
        if s:
            return s
    return None


def make_bars(path, vol_spike_last=True):
    idx = pd.date_range("2026-11-27 09:30", periods=len(path), freq="5min", tz="America/New_York")
    c = pd.Series(path, index=idx)
    df = pd.DataFrame({"open": c.shift().fillna(c), "close": c})
    df["high"] = df[["open", "close"]].max(axis=1) + 0.05
    df["low"] = df[["open", "close"]].min(axis=1) - 0.05
    df["volume"] = 100_000.0
    if vol_spike_last:
        df.iloc[-1, df.columns.get_loc("volume")] = 250_000
    return df


def test_call():
    # baja suave, luego rebote fuerte => cruce EMA9>21 sobre VWAP
    path = zig(list(np.linspace(100, 98.5, 40)) + list(np.linspace(98.5, 100.6, 12)))
    s = first_signal(path, "bull", "neutral")
    assert s and s.side == "CALL", s
    assert s.stop < s.price < s.target
    print("CALL ok:", s.price, s.stop, s.target, s.reasons)


def test_put():
    path = zig(list(np.linspace(100, 101.5, 40)) + list(np.linspace(101.5, 99.4, 12)))
    s = first_signal(path, "bear", "neutral")
    assert s and s.side == "PUT", s
    assert s.target < s.price < s.stop
    print("PUT ok:", s.price, s.stop, s.target, s.reasons)


def test_filters_block():
    path = zig(list(np.linspace(100, 98.5, 40)) + list(np.linspace(98.5, 100.6, 12)))
    s = first_signal(path, "bear", "neutral")
    assert s is None or s.side != "CALL"          # diario bajista bloquea calls
    s = first_signal(path, "bull", "bear")
    assert s is None or s.side != "CALL"          # SPY bajista bloquea calls
    assert first_signal(path, "bull", "neutral", vol=False) is None  # sin volumen no hay señal
    print("filtros ok")


def test_contract():
    exp = date.today() + timedelta(days=14)
    chain = [
        {"occ_symbol": "X1", "strike": 100, "expiration": exp, "dte": 14, "bid": 2.0, "ask": 2.1, "delta": 0.52, "theta": -0.08, "iv": 0.30},
        {"occ_symbol": "X2", "strike": 105, "expiration": exp, "dte": 14, "bid": 0.4, "ask": 0.5, "delta": 0.20, "theta": -0.05, "iv": 0.32},
        {"occ_symbol": "X3", "strike": 98, "expiration": exp, "dte": 14, "bid": 3.0, "ask": 3.8, "delta": 0.62, "theta": -0.07, "iv": 0.30},  # spread ancho
        {"occ_symbol": "X4", "strike": 100, "expiration": date.today(), "dte": 0, "bid": 0.5, "ask": 0.55, "delta": 0.5, "theta": -0.4, "iv": 0.3},  # 0DTE
    ]
    p = pick_contract(chain, "CALL", 100.6, CONFIG)
    assert p.occ_symbol == "X1", p
    assert p.contracts == int(5000 * 0.015 // (2.05 * 100 * 0.4))
    print("contrato ok:", p)
    # estilo 0DTE barato con la config real
    c0 = [{"occ_symbol": "SPY0", "strike": 101, "expiration": date.today(), "dte": 0, "bid": 0.45, "ask": 0.48, "delta": 0.30, "theta": -0.25, "iv": 0.18},
          {"occ_symbol": "SPYexp", "strike": 100, "expiration": date.today(), "dte": 0, "bid": 1.10, "ask": 1.15, "delta": 0.52, "theta": -0.5, "iv": 0.18}]
    p0 = pick_contract(c0, "CALL", 100.6, _C)
    assert p0.occ_symbol == "SPY0" and p0.contracts == 1, p0
    print("0DTE ok:", p0.occ_symbol, p0.mid, "contratos", p0.contracts, "pérdida máx", p0.max_loss_usd)


def test_outcome():
    bars = pd.DataFrame({"high": [101, 103], "low": [99.5, 100]})
    assert resolve_outcome({"side": "CALL", "stop": 99, "target": 102.5}, bars) == "TARGET"
    assert resolve_outcome({"side": "CALL", "stop": 99.6, "target": 102.5}, bars) == "STOP"
    print("outcome ok")


def test_bias():
    d = pd.DataFrame({"close": np.linspace(90, 110, 40)})
    assert daily_bias(d) == "bull"
    assert daily_bias(pd.DataFrame({"close": np.linspace(110, 90, 40)})) == "bear"
    print("bias ok")


if __name__ == "__main__":
    for t in [test_call, test_put, test_filters_block, test_contract, test_outcome, test_bias]:
        t()
    print("\nTodo pasó ✅")
