"""Pruebas sin internet: python test_strategy.py"""
from datetime import date, timedelta
import numpy as np
import pandas as pd

from agent import CONFIG as _AGENT_C
_C = dict(_AGENT_C, cross_entries=True)  # los tests de cruce siguen probando esa lógica
CONFIG = dict(_C, dte_min=7, dte_max=21, delta_min=0.45, delta_max=0.65, target_delta=0.55,
              max_premium=15.0, account_size=5000, risk_per_trade_pct=0.015, option_stop_pct=0.40,
              option_stop_by_dte=None)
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
    # X1 arriesga $82 (2.05 x 100 x 40%) y el límite es $75: ya no se sugiere algo que no cabe
    assert pick_contract(chain, "CALL", 100.6, CONFIG) is None
    p = pick_contract(chain, "CALL", 100.6, dict(CONFIG, risk_per_trade_pct=0.02))
    assert p.occ_symbol == "X1", p
    assert p.contracts == int(5000 * 0.02 // (2.05 * 100 * 0.4))
    print("contrato ok:", p)
    # estilo 0DTE barato con la config real
    c0 = [{"occ_symbol": "SPY0", "strike": 101, "expiration": date.today(), "dte": 0, "bid": 0.45, "ask": 0.48, "delta": 0.30, "theta": -0.25, "iv": 0.18},
          {"occ_symbol": "SPYexp", "strike": 100, "expiration": date.today(), "dte": 0, "bid": 1.10, "ask": 1.15, "delta": 0.52, "theta": -0.5, "iv": 0.18}]
    p0 = pick_contract(c0, "CALL", 100.6, dict(_C, max_premium=0.80))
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


def test_events():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import events
    ny = ZoneInfo("America/New_York")
    assert events.premarket_events(date(2026, 12, 4))          # empleo antes de abrir
    assert not events.intraday_events(date(2026, 12, 4))
    assert events.intraday_events(date(2026, 12, 9))            # Fed con el mercado abierto
    fed = datetime(2026, 12, 9, 12, 30, tzinfo=ny)
    assert events.blocked_by_event(fed, 120, 60)                # 1.5 h antes: bloqueado
    assert not events.blocked_by_event(datetime(2026, 12, 9, 10, 0, tzinfo=ny), 120, 60)
    assert not events.blocked_by_event(datetime(2026, 12, 8, 13, 0, tzinfo=ny), 120, 60)
    print("noticias ok")


def test_option_pnl_and_loss_brake():
    import tempfile, agent
    from pathlib import Path
    from datetime import datetime
    tmp = Path(tempfile.mkdtemp()) / "signals.csv"
    agent.SIGNALS_CSV = tmp
    sent = []
    agent.send = sent.append
    now = datetime.now(agent.NY).replace(second=0, microsecond=0)
    t = (now - pd.Timedelta(minutes=30))
    occ = "SPY" + now.strftime("%y%m%d") + "C00600000"
    base = {"symbol": "SPY", "side": "CALL", "price": 600, "stop": 598, "target": 604,
            "reasons": "x", "contract": occ, "mid": 0.50, "delta": 0.3, "contracts": 1,
            "outcome": "", "resolved_at": ""}
    agent.write_signals([dict(base, time=str(t))])
    idx = pd.date_range(t + pd.Timedelta(minutes=5), periods=3, freq="5min")
    bars = pd.DataFrame({"high": [600.5] * 3, "low": [599.5] * 3, "close": [600] * 3}, index=idx)
    # la acción no tocó nada, pero el boleto ya vale 0.20 (-60%) => STOP_OPCION
    agent.option_bids = lambda c, occs: {occ: 0.20}
    agent.update_outcomes({"SPY": bars}, opt_client=object())
    r = agent.read_signals()[0]
    assert r["outcome"] == "STOP_OPCION", r
    assert float(r["opt_pnl_pct"]) == -60.0 and float(r["opt_pnl_usd"]) == -30.0, r
    assert agent.losses_today(now.date()) == 1
    # la acción tocó TARGET pero el boleto vale menos que la entrada => cuenta como pérdida
    rows = agent.read_signals()
    rows.append(dict(base, time=str(t), stop=590, target=600.4))
    agent.write_signals(rows)
    agent.option_bids = lambda c, occs: {occ: 0.45}
    agent.update_outcomes({"SPY": bars}, opt_client=object())
    r2 = agent.read_signals()[1]
    assert r2["outcome"] == "TARGET" and float(r2["opt_pnl_pct"]) == -10.0, r2
    assert agent.losses_today(now.date()) == 2
    # vencido ayer: se valora por lo que valía adentro al cierre
    assert agent.intrinsic(occ, 601.25) == 1.25 and agent.intrinsic(occ, 599) == 0
    print("boleto real + freno ok")


def test_compare_expirations():
    # mismo setup: boleto de hoy vs uno de 5 días vs uno de 25 días (caro)
    t = date.today()
    c = [
        {"occ_symbol": "HOY", "strike": 101, "expiration": t, "dte": 0, "bid": 0.30, "ask": 0.32,
         "delta": 0.30, "theta": -0.60, "gamma": 0.10, "iv": 0.20},
        {"occ_symbol": "5D", "strike": 101, "expiration": t + timedelta(days=5), "dte": 5, "bid": 0.70, "ask": 0.74,
         "delta": 0.38, "theta": -0.10, "gamma": 0.08, "iv": 0.20},
        {"occ_symbol": "25D", "strike": 100, "expiration": t + timedelta(days=25), "dte": 25, "bid": 2.40, "ask": 2.46,
         "delta": 0.45, "theta": -0.04, "gamma": 0.04, "iv": 0.20},
    ]
    p = pick_contract(c, "CALL", 100.0, _C, move=1.0)
    assert p is not None and p.occ_symbol in ("HOY", "5D"), p     # el de 25 días no cabe en $30
    assert p.stop_pct == (0.5 if p.dte == 0 else 0.4)
    assert p.contracts >= 1 and p.max_loss_usd <= 30
    if p.better_but_expensive:
        assert "no cabe" in p.better_but_expensive
    # con una cuenta grande el de 25 días sí entra en la comparación
    big = dict(_C, account_size=20000, max_premium=5.0)
    pb = pick_contract(c, "CALL", 100.0, big, move=1.0)
    assert pb is not None and pb.est_reward_risk is not None
    print("comparar vencimientos ok:", p.occ_symbol, p.est_reward_risk, "R ·", p.better_but_expensive,
          "| cuenta grande:", pb.occ_symbol)


def test_a_plus_rule():
    import tempfile, agent
    from pathlib import Path
    from types import SimpleNamespace
    agent.SIGNALS_CSV = Path(tempfile.mkdtemp()) / "signals.csv"
    agent.send = lambda m: None
    day = date(2026, 12, 2)           # sin noticias
    good = SimpleNamespace(est_reward_risk=2.4)
    assert agent.is_a_plus(good, day)
    assert not agent.is_a_plus(SimpleNamespace(est_reward_risk=1.5), day)
    assert not agent.is_a_plus(good, date(2026, 12, 4))    # día de empleo
    unlocked, n, _ = agent.a_plus_unlocked()
    assert not unlocked and n == 0                          # se gana con 50 señales
    rows = [{"time": "2026-11-01T10:00", "outcome": "TARGET", "opt_pnl_usd": "10"}] * 50
    agent.write_signals(rows)
    assert agent.a_plus_unlocked()[0]
    agent.write_signals([dict(r, opt_pnl_usd="-10") for r in rows])
    assert not agent.a_plus_unlocked()[0]                   # 50 señales pero perdiendo: no
    print("regla A+ ok")


def test_pasa_shows_contract():
    import agent
    from strategy import closest_unaffordable
    from types import SimpleNamespace
    t = date.today()
    c = [{"occ_symbol": "AAPL", "strike": 285, "expiration": t + timedelta(days=3), "dte": 3,
          "bid": 2.40, "ask": 2.50, "delta": 0.32, "theta": -0.20, "gamma": 0.03, "iv": 0.25}]
    assert pick_contract(c, "CALL", 280.0, _C, move=2.0) is None
    near = closest_unaffordable(c, "CALL", 280.0, _C, move=2.0)
    assert near and near["risk_usd"] == round(2.45 * 100 * 0.4, 2), near
    sig = SimpleNamespace(symbol="AAPL", side="CALL", price=280.0, target=283.0, stop=278.5)
    msg = agent.format_alert(sig, None, None, near)
    assert "285" in msg and "$245" in msg and "$98" in msg and "PASA" in msg, msg
    print(msg)
    print("PASA con contrato ok")


def test_news():
    import news, agent
    from types import SimpleNamespace
    from datetime import datetime
    sc, tags = news.importance("Trump reportedly considering US government stake in Nvidia")
    assert sc == 3 and "stake" in tags, (sc, tags)
    assert news.importance("Nvidia shares: 3 things to know")[0] == 0
    # precio: noticia 10:00, sube 2% con 3x volumen => ola
    idx = pd.date_range("2026-12-01 09:40", periods=40, freq="1min", tz="America/New_York")
    close = [150.0] * 20 + [150 + 0.15 * i for i in range(1, 21)]
    vol = [1000] * 20 + [3000] * 20
    bars = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": vol}, index=idx)
    r = news.reaction(bars, pd.Timestamp("2026-12-01 10:00", tz="America/New_York"))
    assert 1.8 <= r["move_pct"] <= 2.1 and r["vol_ratio"] >= 2.5, r
    assert "Ola formándose" in news.wave_read(r) and "NO entres" in news.wave_read(r)
    assert "Sin ola" in news.wave_read({"move_pct": 0.2, "vol_ratio": 1.0})
    # news_watch: manda la de Nvidia, ignora la nota genérica de 20 tickers
    sent = []
    agent.send = sent.append
    items = [
        {"id": 1, "headline": "Trump reportedly considering US stake in Nvidia", "source": "Benzinga",
         "created_at": pd.Timestamp("2026-12-01 15:00", tz="UTC"), "symbols": ["NVDA"], "url": "", "summary": ""},
        {"id": 2, "headline": "Stocks to watch today", "source": "Benzinga",
         "created_at": pd.Timestamp("2026-12-01 15:01", tz="UTC"), "symbols": ["A%d" % i for i in range(20)] + ["NVDA"],
         "url": "", "summary": ""},
    ]
    news.fetch = lambda c, syms, start, limit=50: items
    agent.get_bars = lambda c, syms, tf, days: {"NVDA": bars}
    st = {}
    agent.news_watch(None, None, st, datetime(2026, 12, 1, 10, 30, tzinfo=agent.NY))
    assert len(sent) == 1 and "NVDA" in sent[0] and "Trump" in sent[0], sent
    assert "Ola formándose" in sent[0], sent[0]
    agent.news_watch(None, None, st, datetime(2026, 12, 1, 10, 33, tzinfo=agent.NY))
    assert len(sent) == 1                                     # no repite
    print(sent[0])
    print("noticias ok")


def test_explicit_alert():
    import agent
    from types import SimpleNamespace
    t = date.today() + timedelta(days=3)
    pick = SimpleNamespace(occ_symbol="NVDA", strike=155.0, expiration=str(t), dte=3, bid=0.60, ask=0.64,
                           mid=0.62, spread_pct=6.0, delta=0.35, theta_day_usd=-8.0, iv=55.0, breakeven=155.62,
                           breakeven_move_pct=2.0, expected_move_pct=4.0, contracts=1, max_loss_usd=24.8,
                           stop_pct=0.4, est_reward_risk=2.1, better_but_expensive=None)
    sig = SimpleNamespace(symbol="NVDA", side="CALL", price=152.5, stop=150.8, target=157.2,
                          reasons=["rompió máximo con volumen", "arriba del VWAP"])
    m = agent.format_alert(sig, pick)
    for must in ["COMPRA", "strike $155", "Orden LÍMITE a $0.62", "pierdes ~$25", "baja a $0.37",
                 "llega a $1.24", "12:45 pm", "Trade Options", "Stop limit", "Good till canceled"]:
        assert must in m, (must, m)
    assert agent.readable("NVDA261204C00155000") == "NVDA CALL $155 vence 12/4"
    print(m)
    print("alerta explícita ok")


def test_stretch():
    from strategy import daily_atr, stretch_check
    d = pd.DataFrame({"high": [102.0] * 20, "low": [98.0] * 20, "close": [100.0] * 20})
    atr = daily_atr(d)
    assert atr == 4.0, atr
    today = pd.DataFrame({"open": [100.0, 101.0], "close": [101.0, 103.5]})
    cfg = {"max_atr_used": 0.75}
    # abrió en 100, ya va en 103.5: usó 88% de su movimiento normal => estirado
    assert "88%" in stretch_check(today, "CALL", 103.5, 104.5, atr, cfg)
    # va en 101 (25%), meta 102: hay espacio
    assert stretch_check(today, "CALL", 101.0, 102.0, atr, cfg) is None
    # va en 101.5 (37%), meta 104.5: necesita 3, le quedan 2.5 => no hay espacio
    assert "más de lo que" in stretch_check(today, "CALL", 101.5, 104.5, atr, cfg)
    # un PUT con el precio subiendo no está estirado para abajo
    assert stretch_check(today, "PUT", 103.5, 102.5, atr, cfg) is None
    print("filtro estirado ok")


def test_brake_ignores_pasa():
    import tempfile, agent
    from pathlib import Path
    agent.SIGNALS_CSV = Path(tempfile.mkdtemp()) / "signals.csv"
    t = "2026-12-01T10:15:00-05:00"
    pasa = {"time": t, "symbol": "AAPL", "side": "CALL", "outcome": "STOP", "contract": "", "mid": ""}
    real = {"time": t, "symbol": "IWM", "side": "PUT", "outcome": "STOP",
            "contract": "IWM261201P00230000", "mid": "0.40", "opt_pnl_pct": "-50"}
    agent.write_signals([pasa, pasa, real])
    assert agent.losses_today(date(2026, 12, 1)) == 1
    assert agent.CONFIG["max_losses_per_day"] == 3
    print("freno solo cuenta reales ok")


def test_pullback_entry():
    from strategy import check_signal
    import numpy as np
    # tendencia alcista suave, retroceso a la EMA9 y vela que vuelve a empujar
    n = 60
    idx = pd.date_range("2026-12-02 09:30", periods=n, freq="5min", tz="America/New_York")
    base = np.linspace(100, 106, n - 3)
    close = list(base) + [105.6, 105.4, 106.3]          # respira 2 velas y rebota
    high = [c + 0.15 for c in close]; low = [c - 0.15 for c in close]
    low[-2] = 105.05                                     # toca la zona de la EMA9
    high[-2] = 105.5
    vol = [1000] * (n - 1) + [1400]
    df = pd.DataFrame({"open": close, "high": high, "low": low, "close": close, "volume": vol}, index=idx)
    cfg = dict(_C, pullback_entries=True, require_daily_bias=True, rsi_pb_max=85)  # datos sintéticos: RSI alto
    sig = check_signal("TEST", df, cfg, "bull", "neutral")
    assert sig is not None and sig.side == "CALL", sig
    assert "retroceso" in sig.reasons[0], sig.reasons
    assert sig.stop < 105.05 and sig.target > sig.price
    # sin retroceso (subida recta) no hay señal de retroceso
    df2 = df.copy(); df2["low"] = df2["close"] - 0.15
    df2.iloc[-2, df2.columns.get_loc("low")] = df2["close"].iloc[-2] + 0.5
    s2 = check_signal("TEST", df2, dict(cfg, pullback_entries=True), "bull", "neutral")
    assert s2 is None or "retroceso" not in s2.reasons[0], s2
    print("retroceso ok:", sig.side, sig.price, "stop", sig.stop, "meta", sig.target)


def test_backtest_config():
    from agent import CONFIG as live
    from strategy import check_signal
    assert live["cross_entries"] is False and live["pullback_entries"] is False   # entradas del día apagadas
    assert live["start_time"] == "10:00" and live["last_entry_time"] == "11:00"
    print("config según backtest ok")


def test_night_watch():
    import night
    from datetime import datetime
    ny = night.NY
    idx = pd.date_range("2026-12-02 15:00", "2026-12-02 22:00", freq="5min", tz=ny)
    close = [6000.0] * len(idx)
    df = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1}, index=idx)
    # cae 0.8% en la última hora y 1.2% desde las 4 pm
    df.iloc[-12:, df.columns.get_loc("close")] = [6000 - i * 6 for i in range(12)]
    df.iloc[-1, df.columns.get_loc("close")] = 5928.0
    now = datetime(2026, 12, 2, 22, 5, tzinfo=ny)
    sent = set()
    msgs = night.check("ES=F", df, now, sent)
    kinds = sorted(m[0] for m in msgs)
    assert kinds == ["nivel", "rápido"], msgs
    assert night.check("ES=F", df, now, sent) == []                 # no repite
    txt = night.fmt(*msgs[0], now, "Fed official warns on inflation")
    assert "S&P 500" in txt and "Solo aviso" in txt and "Asia" in txt, txt
    old = datetime(2026, 12, 3, 2, 0, tzinfo=ny)                     # datos viejos => nada
    assert night.check("ES=F", df, old, set()) == []
    print(txt)
    print("vigía nocturno ok")


if __name__ == "__main__":
    for t in [test_call, test_put, test_filters_block, test_contract, test_outcome, test_bias,
              test_events, test_option_pnl_and_loss_brake,
              test_compare_expirations, test_a_plus_rule,
              test_pasa_shows_contract, test_news,
              test_explicit_alert, test_stretch,
              test_brake_ignores_pasa, test_pullback_entry,
              test_backtest_config, test_night_watch]:
        t()
    print("\nTodo pasó ✅")
