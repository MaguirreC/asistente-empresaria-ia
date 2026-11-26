"""Qué modelo atiende cada turno.

El rápido (Haiku) atiende por defecto: resultados, horarios, preguntas de la
base de conocimiento. El avanzado (Sonnet) entra donde se nota la diferencia:
vender, asesorar, reclamos, frustración, juego problemático.

Se pasa al avanzado por dos vías:
1. **Señales en código** (`_SENALES`), baratas y predecibles. Deliberadamente
   amplias: escalar de más cuesta unos centavos; no escalar una venta o un
   reclamo cuesta la venta o el cliente.
2. **El propio modelo rápido**, con la herramienta `pedir_asesor_avanzado`
   cuando ve que la conversación lo supera (ver `nucleo.py`).

Una vez en el avanzado, la conversación se queda ahí `AGENTE_TURNOS_AVANZADO`
turnos: alternar en cada mensaje cambia el tono y desperdicia el caché, que
es por modelo.
"""
import re
import unicodedata
from typing import NamedTuple

from app.agente.memoria import Conversacion
from app.config import settings

# Conversaciones más largas que esto suelen ser enredadas o de venta.
TURNOS_PARA_ESCALAR = 12


class Eleccion(NamedTuple):
    modelo: str
    esfuerzo: str
    avanzado: bool
    motivo: str


def _plano(texto: str) -> str:
    texto = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


_PRODUCTO = (
    r"(chance|chances|astro|astros|baloto|balotos|miloto|chance millonario|"
    r"doble play|betplay|loteria|billete|recarga|paquete)"
)

_SENALES: tuple[tuple[str, re.Pattern], ...] = (
    ("compra", re.compile(
        r"\b(quiero|quisiera|me gustaria|voy a|puedo|como)\b.{0,20}\b"
        r"(jugar|comprar|apostar|hacer|recargar)\b"
        r"|\b(recomienda|recomiendas|recomendaria|me conviene|cual es mejor|"
        r"que me sirve|que juego|que puedo jugar)\b"
        # Como se pide en la calle: "para hacer un astro porfa", "hágame un
        # chance", "me hace un baloto". Lo primero solo pedía "quiero hacer" y
        # "para hacer un astro" se fue al modelo rápido, que inventó que Astro
        # Sol había cerrado (eran las 10 a. m.).
        rf"|\b(hacer|hace|haga|hagame|hazme|hagan|jugar|juego|juega|jugarle|"
        rf"comprar|compro|apostar|apuesto|armar|armame|meter|meterle|regalame|"
        rf"deme|dame|me da|me vende|vendame|sacar|saqueme)\b.{{0,25}}\b{_PRODUCTO}\b"
        # "armémelo con el 4521", "juéguemelo en el sol": el producto ya se
        # nombró antes, así que no se exige. Lo atendía el modelo rápido y
        # volvía a preguntar el valor que la persona ya había dicho.
        r"|\b(armemelo|armelo|armela|jueguelo|juegueme|jueguemelo|hagamelo|"
        r"dejemelo|comprelo|compremelo)\b"
        # "un chance de 2 mil", "dos astros", "un baloto por favor"
        rf"|\b(un|una|unos|dos|tres|cuatro)\s+{_PRODUCTO}\b"
        # "hazme el 4521 en las dos primeras": pedir un número es comprar,
        # aunque no nombre el producto. Lo atendía el modelo rápido, que armó
        # la primera lotería e inventó la segunda ("Bogotá Noche").
        r"|\b(hazme|hagame|haga|hace|ponme|pongame|juegame|jueguele|juegale|"
        r"metele|metale|dame|deme|quiero|quisiera|regalame)\b.{0,20}\b\d{3,4}\b"
        # "quiero ganarme 400 mil": es pedir asesoría de compra aunque no
        # nombre producto. Lo atendía el modelo rápido, que improvisó cifras.
        r"|\b(ganarme|ganar|sacarme|sacar|pegarle)\b.{0,15}\b\d+\s*(mil|millon|millones|k)\b"
        r"|\b(ganarme|ganar)\b.{0,10}\$?\s*\d{3}[.\d]*"
    )),
    ("reclamo", re.compile(
        r"\b(reclamo|queja|estafa|robo|robaron|devuelvan|reembolso|denuncia|"
        r"no me (pagaron|llego|aparece)|me cobraron|cobro doble|"
        r"descontaron)\b"
    )),
    ("frustracion", re.compile(
        r"\b(no me entiende[sn]?|ya (te|le) dije|no sirve[sn]?|pesimo|"
        r"que mal servicio|hablar con (alguien|una persona|un humano|un asesor))\b"
    )),
    ("juego_responsable", re.compile(
        r"\b(deuda|deudas|endeudad\w*|prestamo|no puedo parar|adiccion|"
        r"adicto|recuperar lo que perdi|necesito ganar|perdi todo|ansiedad)\b"
    )),
)


def senal(texto: str) -> str | None:
    plano = _plano(texto)
    for nombre, patron in _SENALES:
        if patron.search(plano):
            return nombre
    return None


def hay_senal_juego_problematico(textos: list[str]) -> bool:
    """Si en algún mensaje de la persona hubo señales de juego problemático.
    Con eso no se hace venta cruzada en toda la conversación."""
    patron = dict(_SENALES)["juego_responsable"]
    return any(patron.search(_plano(t)) for t in textos)


def avanzado(motivo: str) -> Eleccion:
    return Eleccion(
        settings.agente_modelo_avanzado, settings.agente_esfuerzo_avanzado, True, motivo
    )


def elegir(conv: Conversacion, texto_usuario: str) -> Eleccion:
    if conv.turnos_avanzado > 0:
        return avanzado("continuidad")
    motivo = senal(texto_usuario)
    if motivo:
        return avanzado(motivo)
    if conv.turnos >= TURNOS_PARA_ESCALAR:
        return avanzado("conversacion_larga")
    return Eleccion(
        settings.agente_modelo_rapido, settings.agente_esfuerzo_rapido, False, "por_defecto"
    )
