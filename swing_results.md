# Backtest de varios días (6 años, velas diarias)

Señal al cierre, entrada a la apertura del día siguiente. R = ganancia en unidades de riesgo.
Expectativa positiva y estable en las dos mitades = ventaja real.

| Estrategia | Lado | Ops | % ganadoras | Expectativa | Días prom. | Mitad 1 | Mitad 2 | Solo índices |
|---|---|---|---|---|---|---|---|---|
| azar | CALL | 1598 | 50% | +0.12R | 9.9 | +0.15R | +0.09R | +0.11R (729) |
| retroceso | CALL | 600 | 48% | +0.06R | 9.6 | +0.05R | +0.07R | +0.02R (315) |
| retroceso | PUT | 282 | 41% | -0.04R | 9.6 | +0.04R | -0.15R | -0.12R (106) |
| rsi2 | CALL | 742 | 70% | +0.10R | 3.3 | +0.08R | +0.11R | +0.11R (373) |
| rsi2 | PUT | 399 | 64% | +0.06R | 3.7 | +0.13R | -0.06R | -0.01R (148) |
| ruptura | CALL | 456 | 39% | +0.28R | 16.7 | +0.41R | +0.17R | +0.15R (225) |
| ruptura | PUT | 248 | 29% | -0.12R | 14.4 | +0.00R | -0.28R | -0.27R (104) |

## Por año (todas)

| Año | Ops | Expectativa |
|---|---|---|
| 2021 | 487 | +0.18R |
| 2022 | 760 | +0.01R |
| 2023 | 739 | +0.16R |
| 2024 | 765 | +0.15R |
| 2025 | 732 | +0.14R |
| 2026 | 842 | -0.02R |