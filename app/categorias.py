"""Para qué usan el asistente: comprar, resolver un problema, informarse.

El panel ya sabe CUÁNTAS consultas hubo y cuáles no se supieron responder,
pero no PARA QUÉ vino la gente. Sin eso no se puede decidir si el asistente
está sirviendo de vendedor o de mesa de ayuda, que es la pregunta de negocio.

## Se clasifica al LEER, no al escribir

Este módulo lo usa `analitica.resumen()` sobre los registros ya guardados, no
`analitica.registrar()`. Es a propósito:

- funciona **retroactivamente**: los registros de meses atrás quedan
  clasificados el día que se despliega esto, no solo los nuevos;
- las reglas se pueden **corregir y volver a medir** el mismo período, cosa
  imposible si la categoría quedara congelada en la fila;
- **no toca la ruta de respuesta** al usuario: cero riesgo sobre el chat.

El costo es recorrer los ítems al abrir el panel. A este volumen no se nota.

## Tres señales, de más a menos confiable

1. **`accion`** — viene de un botón, la intención es exacta, no se adivina.
2. **`pregunta`** — palabras clave, solo para lo que el botón no decidió.
3. **`documentos`** — qué .md usó el retrieval ya es una clasificación
   temática hecha por el propio buscador.

Mismo criterio que `router.py`: **ante la duda, no clasificar**. Un `otro`
honesto es más útil que un `compra` inventado, porque el número se va a usar
para tomar decisiones.
"""

import re
import unicodedata

# --- Intenciones -----------------------------------------------------------
COMPRA = "compra"            # quiere jugar, apostar o recargar
PROBLEMA = "problema"        # algo le falló y viene a que se lo resuelvan
INFORMACION = "informacion"  # cómo funciona, horarios, resultados, premios
CUENTA = "cuenta"            # registro, contraseña, saldo, sus datos
NAVEGACION = "navegacion"    # abrió el menú; no es un caso, es un clic
OTRO = "otro"                # no se pudo determinar — se deja visible aparte

INTENCIONES = (COMPRA, PROBLEMA, INFORMACION, CUENTA, NAVEGACION, OTRO)

SIN_TEMA = "-"


# --- Señal 1: la acción del botón ------------------------------------------
# La más confiable de las tres. Las claves son los valores de `ACCION_*` de
# `router.py`; si allí se agrega una acción nueva y no se agrega aquí, cae en
# `OTRO` — visible en el panel, que es justo lo que debe pasar para notarlo.
_POR_ACCION: dict[str, tuple[str, str]] = {
    # Jugar: flujo guiado de compra. El tema sale de la acción misma.
    "jugar_chance": (COMPRA, "chance"),
    "jugar_astro": (COMPRA, "astro"),
    "jugar_chance_millonario": (COMPRA, "chance_millonario"),
    "jugar_doble_play": (COMPRA, "doble_play"),
    "jugar_baloto": (COMPRA, "baloto"),
    "jugar_miloto": (COMPRA, "miloto"),
    "jugar_betplay": (COMPRA, "betplay"),
    # Submenús de juego: todavía no eligió producto, pero la intención de
    # comprar ya es inequívoca — por eso cuentan como compra sin tema.
    "jugar_acumulados": (COMPRA, SIN_TEMA),
    "jugar_lotos": (COMPRA, SIN_TEMA),
    "servicios": (COMPRA, SIN_TEMA),
    # Ayuda dentro de un módulo: el tema real llega en `modulo`, no acá.
    "ayuda_compra": (COMPRA, SIN_TEMA),
    "ayuda_recargas": (COMPRA, "recarga"),
    "ayuda_paquetes": (COMPRA, "paquete"),
    "ayuda_recaudos": (COMPRA, "recaudo"),
    # Problemas. `contacto` es la puerta a PQRS: quien la pulsa no viene a
    # informarse, viene a que le resuelvan algo.
    "problema_compra": (PROBLEMA, SIN_TEMA),
    "contacto": (PROBLEMA, "pqrs"),
    # Información.
    "loterias_hoy": (INFORMACION, "loterias"),
    "acumulados": (INFORMACION, "acumulados"),
    "premios": (INFORMACION, "premios"),
    # Cuenta.
    "registro": (CUENTA, "registro"),
    "ver_saldo": (CUENTA, "saldo"),
    "mis_compras": (CUENTA, "compras"),
    "recargar": (CUENTA, "saldo"),
    # Abrir el menú no es un caso de uso: se aparta para que no infle `otro`
    # ni se cuele entre las categorías reales.
    "menu": (NAVEGACION, SIN_TEMA),
    "otras_consultas": (NAVEGACION, SIN_TEMA),
}


# --- Señal 2: lo que escribió el usuario -----------------------------------
# Solo se consulta cuando el botón no decidió. Deliberadamente corta: cada
# patrón de más es un falso positivo en potencia, y aquí un falso positivo
# contamina una métrica que alguien va a usar para decidir.
#
# Se comparan sobre el texto normalizado (minúsculas, sin tildes ni signos),
# así que se escriben sin tildes.
_TEXTO_PROBLEMA = (
    "no me llego", "no llego", "no me funciona", "no funciona", "no me deja",
    "no puedo", "no aparece", "no me aparece", "no carga", "no me cargo",
    "no recibi", "no me sirve", "me cobraron", "cobro doble", "doble cobro",
    "error", "fallo", "falla", "rechazad", "declinad", "reclamo", "queja",
    "pqrs", "problema", "inconveniente", "devolucion", "reembolso",
    "bloqueada", "bloqueado", "se cayo",
)

# Solo intención de compra EXPLÍCITA. A propósito no entra "como juego" ni
# "como se juega": eso es alguien informándose sobre las reglas, y meterlo
# aquí inflaría la compra con gente que solo estaba leyendo.
_TEXTO_COMPRA = (
    "quiero jugar", "quiero comprar", "quiero apostar", "quiero recargar",
    "necesito recargar", "voy a jugar", "deseo jugar", "deseo comprar",
    "hacer un chance", "hacer un astro",
)

_TEXTO_CUENTA = (
    "mi contrasena", "olvide mi", "recuperar contrasena", "cambiar contrasena",
    "mis datos", "mi perfil", "mi saldo", "mis compras", "iniciar sesion",
    "cerrar sesion", "registrarme", "crear cuenta", "mi cuenta",
)


# --- Señal 3: los documentos que usó el retrieval --------------------------
# Un documento da el TEMA con bastante confianza. La intención no tanto: el
# mismo `premios.md` responde "cómo reclamo" (información) y "no me pagaron"
# (problema). Por eso aquí la intención solo se fija cuando el documento en sí
# ya la implica — los demás la dejan en None y la resuelve el texto.
_POR_DOCUMENTO: dict[str, tuple[str | None, str]] = {
    "transacciones-declinadas": (PROBLEMA, "pagos"),
    "pqrs-y-contacto": (PROBLEMA, "pqrs"),
    "ingreso-y-contrasena": (CUENTA, "ingreso"),
    "registro-y-cuenta": (CUENTA, "registro"),
    "perfil-y-datos-personales": (CUENTA, "perfil"),
    "saldo-y-recargas": (CUENTA, "saldo"),
    "pagos-y-transacciones": (None, "pagos"),
    "premios": (None, "premios"),
    "colillas": (None, "colillas"),
    "cupones": (None, "cupones"),
    "codigos-promocionales": (None, "promociones"),
    "promociones-y-bonos": (None, "promociones"),
    "betplay": (None, "betplay"),
    "horarios-y-loterias": (None, "loterias"),
    "calendario-loterias-tradicionales": (None, "loterias"),
    "legal-y-juego-responsable": (None, "legal"),
    "chance-tradicional": (None, "chance"),
    "chance-millonario": (None, "chance_millonario"),
    "astro": (None, "astro"),
    "baloto": (None, "baloto"),
    "miloto": (None, "miloto"),
    "loteria-tradicional-billetes": (None, "loteria"),
    "recargas-celular": (None, "recarga"),
    "paquetes": (None, "paquete"),
    "recaudos": (None, "recaudo"),
    "otras-modalidades": (None, "otras_modalidades"),
}


def _normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y sin signos — igual que en `router.py`."""
    plano = unicodedata.normalize("NFD", texto.lower())
    plano = "".join(c for c in plano if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9\s]", " ", plano).strip()


def _por_texto(pregunta: str) -> str | None:
    """Intención según lo que escribió. None si no hay señal clara.

    PROBLEMA se evalúa primero a propósito: "quiero jugar pero no me deja" es
    un problema, no una compra. Cuando alguien menciona que algo le falló, eso
    es lo que vino a resolver, sin importar qué más diga la frase.
    """
    plano = f" {_normalizar(pregunta)} "
    if any(p in plano for p in _TEXTO_PROBLEMA):
        return PROBLEMA
    if any(p in plano for p in _TEXTO_COMPRA):
        return COMPRA
    if any(p in plano for p in _TEXTO_CUENTA):
        return CUENTA
    return None


def _por_documentos(documentos: list) -> tuple[str | None, str]:
    """(intención, tema) del primer documento reconocido.

    El primero y no una mezcla de todos: el retrieval los devuelve ordenados
    por puntaje, así que el primero es el que más pesó en la respuesta.
    """
    for doc in documentos or []:
        nombre = str(doc).removesuffix(".md")
        if nombre in _POR_DOCUMENTO:
            return _POR_DOCUMENTO[nombre]
    return None, SIN_TEMA


def clasificar(item: dict) -> tuple[str, str]:
    """(intención, tema) de un registro de analítica tal como está en la tabla.

    Nunca lanza: un registro raro cae en `(OTRO, SIN_TEMA)`. Esto corre dentro
    del panel y una fila malformada no puede tumbar el reporte entero.
    """
    accion = str(item.get("accion") or "-")
    origen = str(item.get("origen") or "")
    modulo = str(item.get("modulo") or "-")
    pregunta = str(item.get("pregunta") or "")
    documentos = list(item.get("documentos") or [])

    intencion, tema = _POR_ACCION.get(accion, (None, SIN_TEMA))

    # Un turno de flujo guiado es una compra en curso, aunque no traiga
    # `accion`: solo se entra ahí armando una apuesta o una recarga. Es la
    # señal más fuerte que existe después del botón.
    if intencion is None and origen == "flujo":
        intencion = COMPRA

    doc_intencion, doc_tema = _por_documentos(documentos)

    if intencion is None:
        intencion = _por_texto(pregunta) or doc_intencion
    # El modelo respondió apoyado en la base de conocimiento y nada indicó
    # problema ni compra: eso es alguien informándose.
    if intencion is None and documentos:
        intencion = INFORMACION

    if tema == SIN_TEMA:
        tema = doc_tema
    if tema == SIN_TEMA and modulo != "-":
        tema = modulo

    return intencion or OTRO, tema
