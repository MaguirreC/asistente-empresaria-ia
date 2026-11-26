"""Agente conversacional de Facibot (fase 2, en desarrollo).

A diferencia de `/chat`, aquí no hay router, menús ni flujos guiados: el
modelo conversa y decide, y lo que se puede calcular en código se le entrega
como herramienta (horarios, resultados, acumulados, a qué pantalla llevar).

Piezas:
- `memoria.py`   — la conversación se guarda en el servidor (DynamoDB), no
                   viaja con el front. Es lo que permite, más adelante, el
                   canal de WhatsApp, que no manda historial.
- `prompt.py`    — identidad de asesor y la base de conocimiento COMPLETA en
                   el system prompt, cacheada (ya no hay retrieval por TOP_K).
- `modelos.py`   — qué modelo atiende cada turno (rápido o avanzado).
- `herramientas.py` — las de `app/tools/` más las propias del agente.
- `nucleo.py`    — el ciclo modelo ↔ herramientas. Produce eventos neutros
                   del canal; `main.py` los convierte en SSE.

Aislado a propósito: no importa nada de `router.py` ni de `app/flujos/`, y
`/v2/chat` solo existe si `AGENTE_ACTIVO=true`.
"""
