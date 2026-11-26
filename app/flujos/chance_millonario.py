"""Flujo guiado para armar una apuesta de Chance Millonario.

Recoge, en este orden:

    lotería 1 -> lotería 2 -> número 1 -> número 2 -> número 3 -> número 4 -> número 5

y termina devolviéndole al front un formulario con todo listo para mapear.

Es de la misma familia que Doble Play (`knowledge/otras-modalidades.md`,
`knowledge/chance-millonario.md`): se eligen **2 loterías** de las que juegan
hoy y **5 números de 4 cifras**, con la expectativa de que 2 de esos números
coincidan con el resultado de las loterías elegidas. El valor **no se
pregunta**: es fijo, $6.000, a diferencia del chance tradicional.

Las loterías salen de un endpoint propio (`tools/loterias_acumulados.py`),
distinto del de chance tradicional: no recibe fecha (el backend siempre
devuelve las de HOY), así que este flujo no tiene paso de fecha.
"""
import re

from app.flujos.motor import (
    MAXIMO_SIN_AGRUPAR,
    Flujo,
    FlujoNoDisponible,
    Paso,
    formatear_pesos,
    numero_aleatorio,
    paso_jornada,
    paso_loteria,
    pide_aleatorio,
    registrar,
)
from app.tools.loterias_acumulados import loterias_chance_millonario

# Fijo, no se pregunta — a diferencia del chance tradicional.
VALOR_APUESTA = 6_000

CANTIDAD_NUMEROS = 5


# --- Las dos loterías -------------------------------------------------------


def _loterias_disponibles() -> list:
    """Loterías vigentes hoy, o se corta el flujo con un mensaje entendible."""
    loterias = loterias_chance_millonario()
    if loterias is None:
        raise FlujoNoDisponible(
            "No pude consultar las loterías de Chance Millonario en este "
            "momento. 🙏 Inténtalo de nuevo en un rato, o ármalo directamente "
            "en la pantalla."
        )
    if not loterias:
        raise FlujoNoDisponible(
            "Hoy ya no hay loterías disponibles para Chance Millonario. "
            "Escríbeme de nuevo mañana."
        )
    return loterias


def _paso_primera_loteria(datos: dict) -> Paso:
    loterias = _loterias_disponibles()
    if len(loterias) > MAXIMO_SIN_AGRUPAR and "jornada_1" not in datos:
        return paso_jornada(loterias, id="jornada_1")
    return paso_loteria(
        loterias,
        datos.get("jornada_1"),
        pregunta="Vamos a armar tu Chance Millonario. 💰\n\n¿Cuál es la primera lotería que quieres jugar?",
        id="loteria_1",
    )


def _paso_segunda_loteria(datos: dict) -> Paso:
    # La segunda lotería no puede repetir la primera: son 2 loterías
    # distintas, no la misma dos veces.
    loterias = [
        l for l in _loterias_disponibles() if l.codigo != datos["loteria_1"]["codigo"]
    ]
    if len(loterias) > MAXIMO_SIN_AGRUPAR and "jornada_2" not in datos:
        return paso_jornada(loterias, id="jornada_2")
    return paso_loteria(
        loterias,
        datos.get("jornada_2"),
        pregunta="¿Y la segunda lotería?",
        id="loteria_2",
    )


# --- Los 5 números -----------------------------------------------------------

_SOLO_DIGITOS = re.compile(r"\D")


def _interpretar_numero(texto: str, ya_elegidos: list[str]) -> str | None:
    """Los 5 números no se pueden repetir (confirmado con el negocio, 25 nov
    2026): pasó que se armó una apuesta con el 5635 dos veces. El número al
    azar tampoco puede caer en uno ya elegido."""
    digitos = _SOLO_DIGITOS.sub("", texto)
    if len(digitos) == 4:
        return digitos if digitos not in ya_elegidos else None
    if texto.strip() == "1" or pide_aleatorio(texto):
        while True:
            numero = numero_aleatorio(4)
            if numero not in ya_elegidos:
                return numero
    return None


def _paso_numero(indice: int, ya_elegidos: list[str]) -> Paso:
    repetido = (
        f" No puede repetir uno ya elegido ({', '.join(ya_elegidos)})."
        if ya_elegidos else ""
    )
    return Paso(
        id=f"numero_{indice}",
        pregunta=(
            f"Número {indice} de {CANTIDAD_NUMEROS} — ¿cuál eliges?\n\n"
            "Siempre son **4 cifras** (0000 a 9999), sin repetir."
        ),
        opciones=("Elegir un número al azar 🎲",),
        interpretar=lambda texto: _interpretar_numero(texto, ya_elegidos),
        ayuda=(
            "Necesito un número de 4 cifras exactas, distinto de los anteriores."
            f"{repetido} También puedes pedirme uno al azar."
        ),
    )


# --- Ensamblado del flujo ----------------------------------------------------


def _siguiente_paso(datos: dict) -> Paso | None:
    if "loteria_1" not in datos:
        return _paso_primera_loteria(datos)
    if "loteria_2" not in datos:
        return _paso_segunda_loteria(datos)
    for i in range(1, CANTIDAD_NUMEROS + 1):
        if f"numero_{i}" not in datos:
            return _paso_numero(i, [datos[f"numero_{j}"] for j in range(1, i)])
    return None


def _formulario(datos: dict) -> dict:
    return {
        "producto": "chance_millonario",
        "loterias": [datos["loteria_1"], datos["loteria_2"]],
        "numeros": [datos[f"numero_{i}"] for i in range(1, CANTIDAD_NUMEROS + 1)],
        "valor": VALOR_APUESTA,
    }


def _resumen(datos: dict) -> str:
    numeros = ", ".join(f"**{datos[f'numero_{i}']}**" for i in range(1, CANTIDAD_NUMEROS + 1))
    return (
        "¡Listo! Así queda tu Chance Millonario:\n\n"
        f"• **Loterías:** {datos['loteria_1']['nombre']} y {datos['loteria_2']['nombre']}\n"
        f"• **Números:** {numeros}\n"
        f"• **Valor:** {formatear_pesos(VALOR_APUESTA)}\n\n"
        "Te lo dejo cargado en la pantalla de Chance Millonario para que lo "
        "revises y confirmes la compra. 👇"
    )


registrar(
    Flujo(
        producto="chance_millonario",
        siguiente_paso=_siguiente_paso,
        formulario=_formulario,
        resumen=_resumen,
    )
)
