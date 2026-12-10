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
| ruptura | PUT | 248 | 29% | -0.12R | 14.4 | +0.00R | -0.28R | -0.27R (104) |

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
| azar | 1604 | +0.7% | -2% ($994) | 39% | -3% ($428) | 45% | 18 |
| retroceso | 600 | +0.1% | -6% ($990) | 39% | -7% ($493) | 42% | 13 |
| rsi2 | 742 | +0.7% | +3% ($955) | 59% | -3% ($487) | 55% | 6 |
| ruptura | 457 | +1.6% | +4% ($1040) | 25% | +1% ($502) | 32% | 15 |
## Operaciones CORTAS: salir a los 2, 3 o 5 días (solo CALL)

Boletos de 7 días (para 2-3 días) y de 14 días (para 5 días). Incluye costo de entrar y salir.
'Por $100 arriesgados' = cuánto ganarías en promedio por cada $100 que pones en el boleto.

| Estrategia | Días | Ops | Acción prom. | Call: prom. | Call: % gana | Costo call | Spread: prom. | Spread: % gana | Costo spread | Mitad 1 / 2 (spread) |
|---|---|---|---|---|---|---|---|---|---|---|
| azar | 2 | 2405 | +0.25% | -6% | 37% | $374 | -7% | 41% | $230 | -7% / -7% |
| azar | 3 | 2405 | +0.31% | -7% | 34% | $374 | -8% | 41% | $230 | -4% / -12% |
| azar | 5 | 2405 | +0.46% | -1% | 37% | $534 | -6% | 43% | $256 | -4% / -8% |
| retroceso | 2 | 1210 | +0.09% | -6% | 40% | $367 | -9% | 44% | $256 | -8% / -10% |
| retroceso | 3 | 1210 | +0.06% | -10% | 35% | $367 | -12% | 39% | $256 | -11% / -13% |
| retroceso | 5 | 1210 | +0.17% | -5% | 36% | $528 | -10% | 41% | $292 | -11% / -9% |
| rsi2 | 2 | 1423 | +0.34% | +0% | 40% | $351 | -4% | 42% | $241 | -3% / -5% |
| rsi2 | 3 | 1423 | +0.51% | +7% | 42% | $351 | +1% | 46% | $241 | +4% / -1% |
| rsi2 | 5 | 1423 | +0.77% | +9% | 42% | $505 | +0% | 47% | $275 | +4% / -3% |
| ruptura | 2 | 1195 | +0.01% | -13% | 32% | $385 | -15% | 36% | $269 | -14% / -15% |
| ruptura | 3 | 1195 | +0.18% | -14% | 31% | $385 | -14% | 37% | $269 | -13% / -15% |
| ruptura | 5 | 1195 | +0.33% | -7% | 36% | $551 | -8% | 42% | $305 | -4% / -12% |