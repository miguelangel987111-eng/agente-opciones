# Backtest de varios días (6 años, velas diarias)

Señal al cierre, entrada a la apertura del día siguiente. R = ganancia en unidades de riesgo.
Expectativa positiva y estable en las dos mitades = ventaja real.

| Estrategia | Lado | Ops | % ganadoras | Expectativa | Días prom. | Mitad 1 | Mitad 2 | Solo índices |
|---|---|---|---|---|---|---|---|---|
| azar | CALL | 1604 | 50% | +0.12R | 9.9 | +0.15R | +0.09R | +0.11R (730) |
| retroceso | CALL | 600 | 47% | +0.06R | 9.6 | +0.05R | +0.07R | +0.02R (315) |
| retroceso | PUT | 282 | 41% | -0.03R | 9.6 | +0.04R | -0.15R | -0.12R (106) |
| rsi2 | CALL | 742 | 70% | +0.10R | 3.3 | +0.08R | +0.11R | +0.11R (373) |
| rsi2 | PUT | 399 | 64% | +0.06R | 3.7 | +0.13R | -0.06R | -0.01R (148) |
| ruptura | CALL | 457 | 39% | +0.28R | 16.7 | +0.41R | +0.17R | +0.15R (225) |
| ruptura | PUT | 248 | 29% | -0.11R | 14.4 | +0.00R | -0.28R | -0.26R (104) |

## Por año (todas)

| Año | Ops | Expectativa |
|---|---|---|
| 2021 | 487 | +0.18R |
| 2022 | 760 | +0.01R |
| 2023 | 739 | +0.16R |
| 2024 | 765 | +0.15R |
| 2025 | 732 | +0.14R |
| 2026 | 849 | -0.02R |
## Con opciones de 45 días (solo CALL, aproximado con Black-Scholes)

Rendimiento promedio sobre lo que pagas por el contrato. Costo típico por contrato entre paréntesis.

| Estrategia | Ops | Acción (promedio) | Call 45d | % calls ganadoras | Spread +5% | % spreads ganadores | Peor racha de pérdidas seguidas (spread) |
|---|---|---|---|---|---|---|---|
| azar | 1604 | +0.6% | -2% ($994) | 39% | -4% ($428) | 45% | 18 |
| retroceso | 600 | +0.1% | -6% ($990) | 39% | -7% ($493) | 42% | 13 |
| rsi2 | 742 | +0.7% | +3% ($955) | 59% | -3% ($487) | 55% | 6 |
| ruptura | 457 | +1.6% | +4% ($1040) | 25% | +1% ($502) | 32% | 15 |