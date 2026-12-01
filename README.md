# Agente de alertas de opciones

Robot que vigila el mercado de lunes a viernes (6:35 am – 12:30 pm hora de California), detecta setups de **CALL** o **PUT**, escoge el contrato y te manda la alerta por **Telegram**. **No ejecuta órdenes**: tú decides y compras en Robinhood.

Corre gratis en GitHub Actions (`.github/workflows/agente.yml`). Las llaves van en *Settings → Secrets and variables → Actions*:

- `ALPACA_API_KEY`
- `ALPACA_SECRET_KEY`
- `TELEGRAM_BOT_TOKEN`

**Protecciones:**
- **Noticias** (`events.py`): los días de empleo o inflación (CPI) no manda alertas antes de las 7:30 am CA. El día de la Fed no manda nada desde 2 horas antes y te avisa 30 min antes para que salgas. Las fechas se actualizan a mano con el BLS y la Fed (los links están en el archivo).
- **Freno**: después de 3 pérdidas reales en el día (señales con contrato; las PASA no cuentan), no manda más alertas hasta mañana.
- **Resultado real**: además de si la acción llegó al target o al stop, guarda cuánto ganó o perdió el *boleto* (precio de venta = bid, aproximado del feed gratis).

Cada señal queda en `signals.csv`, marcada TARGET o STOP según lo que toque primero. En Telegram, durante el horario de mercado: `/estado`, `/reporte`.

Los ajustes (capital, riesgo, watchlist, DTE, delta) están en el bloque `CONFIG` de `agent.py`.

No es una recomendación de inversión.
