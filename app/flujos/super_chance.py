"""Receta de Súper Chance.

Lo mismo que pide la pantalla real de Súper Chance (captura del 25 nov 2026):

    fecha -> lotería -> número de 3 cifras -> valor ($4.500 / $5.500 / $6.000)

Diferencias con el chance tradicional (`chance.py`), según
`knowledge/otras-modalidades.md` y el backend de ventas:
- Tiene su propio listado de loterías: `/chance/loterias` con
  `codeProducto=2072` (el chance tradicional usa 2033). En el backend,
  `ColillaServiceImpl.PRODUCT_ID_SUPERCHANCE = 2072`.
- Siempre se apuesta a **3 cifras**.
- No hay modalidades ni valor libre: se elige uno de **tres valores fijos**,
  cada uno con su premio fijo.

La compra se valida en el backend con el mismo `/chance/validar` que el chance
(`productId` 2072). En qué campo de la apuesta manda el front el valor
(`valorDirecto`, probablemente) es decisión del front: aquí el formulario solo
dice `valor`. **Falta confirmarlo con el front** (CONTRATO_FRONT.md § 7.4).

Hoy solo la usa el agente (`app/agente/compras.py`): el router del bot
actual no arranca este flujo.
"""
import re

from app.flujos.chance import _fechas_disponibles
from app.flujos.motor import (
    MAXIMO_SIN_AGRUPAR,
    Flujo,
    FlujoNoDisponible,
    Paso,
    elegir_de,
    formatear_pesos,
    numero_aleatorio,
    paso_jornada,
    paso_loteria,
    pide_aleatorio,
    registrar,
)
from app.tools.loterias import loterias_para_fecha

CODIGO_PRODUCTO = "2072"
PRODUCT_ID = 2072

# (valor, premio) — `knowledge/otras-modalidades.md`. Si cambian allá, aquí.
VALORES: tuple[tuple[int, int], ...] = (
    (4_500, 1_740_000),
    (5_500, 2_130_000),
    (6_000, 2_290_000),
)


def _paso_fecha() -> Paso:
    pares = _fechas_disponibles()
    return Paso(
        id="fecha",
        pregunta="¿Para qué día quieres jugar el Súper Chance?",
        opciones=tuple(etiqueta for etiqueta, _ in pares),
        interpretar=lambda texto: elegir_de(texto, pares),
        ayuda="No identifiqué ese día. Elige uno de la lista.",
    )


def _consultar(fecha: str) -> list:
    loterias = loterias_para_fecha(fecha, CODIGO_PRODUCTO)
    if loterias is None:
        raise FlujoNoDisponible(
            "No pude consultar las loterías del Súper Chance en este momento. "
            "Inténtalo de nuevo en un rato, o ármalo en la pantalla de Súper Chance."
        )
    if not loterias:
        raise FlujoNoDisponible(
            f"Para el {fecha} ya no hay loterías disponibles para Súper Chance."
        )
    return loterias


def _interpretar_numero(texto: str) -> str | None:
    digitos = re.sub(r"\D", "", texto)
    if len(digitos) == 3:
        return digitos
    if pide_aleatorio(texto):
        return numero_aleatorio(3)
    return None


def _paso_numero() -> Paso:
    return Paso(
        id="numero",
        pregunta="¿Qué número de **3 cifras** (000 a 999) quieres jugar?",
        opciones=("Elegir un número al azar 🎲",),
        interpretar=_interpretar_numero,
        ayuda="En Súper Chance el número es siempre de 3 cifras exactas. Por ejemplo: 589.",
    )


def _etiqueta_valor(valor: int, premio: int) -> str:
    return f"{formatear_pesos(valor)} — paga {formatear_pesos(premio)}"


def _interpretar_valor(texto: str) -> int | None:
    """Acepta la etiqueta, el monto ("5500", "5.500", "5 mil 500") o "5 mil"."""
    por_etiqueta = elegir_de(texto, [(_etiqueta_valor(v, p), v) for v, p in VALORES])
    if por_etiqueta is not None:
        return por_etiqueta
    plano = texto.lower().replace(".", "").replace(",", "")
    mil = re.search(r"(\d+)\s*mil(?:\s*(\d{3}))?", plano)
    if mil:
        monto = int(mil.group(1)) * 1000 + int(mil.group(2) or 0)
    else:
        digitos = re.sub(r"\D", "", plano)
        monto = int(digitos) if digitos else None
    return monto if monto in {v for v, _ in VALORES} else None


def _paso_valor() -> Paso:
    return Paso(
        id="valor",
        pregunta="¿Con qué valor lo juegas? Son valores fijos, cada uno con su premio:",
        opciones=tuple(_etiqueta_valor(v, p) for v, p in VALORES),
        interpretar=_interpretar_valor,
        ayuda="Solo se puede jugar con $4.500, $5.500 o $6.000.",
    )


def _siguiente_paso(datos: dict) -> Paso | None:
    if "fecha" not in datos:
        return _paso_fecha()
    if "loteria" not in datos:
        loterias = _consultar(datos["fecha"])
        if len(loterias) > MAXIMO_SIN_AGRUPAR and "jornada" not in datos:
            return paso_jornada(loterias)
        return paso_loteria(
            loterias, datos.get("jornada"), pregunta="¿Con qué lotería quieres jugar?"
        )
    if "numero" not in datos:
        return _paso_numero()
    if "valor" not in datos:
        return _paso_valor()
    return None


def _premio(valor: int) -> int:
    return next(p for v, p in VALORES if v == valor)


def _formulario(datos: dict) -> dict:
    return {
        "producto": "super_chance",
        "productId": PRODUCT_ID,
        "fecha": datos["fecha"],
        "loteria": datos["loteria"],
        "numero": datos["numero"],
        "valor": datos["valor"],
    }


def _resumen(datos: dict) -> str:
    return (
        "¡Listo! Así queda tu Súper Chance:\n\n"
        f"• **Fecha:** {datos['fecha']}\n"
        f"• **Lotería:** {datos['loteria']['nombre']}\n"
        f"• **Número:** {datos['numero']}\n"
        f"• **Valor:** {formatear_pesos(datos['valor'])} "
        f"(premio: {formatear_pesos(_premio(datos['valor']))})\n\n"
        "Te lo dejo cargado en la pantalla de Súper Chance para que lo revises."
    )


registrar(
    Flujo(
        producto="super_chance",
        siguiente_paso=_siguiente_paso,
        formulario=_formulario,
        resumen=_resumen,
    )
)
