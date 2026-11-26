"""Venta cruzada: al cerrar una compra, qué otro juego ofrecer y con qué gancho.

Lo decide el código y no el modelo, por tres razones:
- Las cifras del gancho (precio, acumulado, el mismo número) tienen que ser
  exactas (regla 1): salen de las recetas y de `acumulados_actuales`.
- Cada producto se ofrece UNA sola vez por conversación
  (`Conversacion.ofertas`): ofrecer de nuevo después de un "no" es presión.
- Nunca se ofrece nada si la persona mostró señales de juego problemático
  (`modelos.hay_senal_juego_problematico`). Juego responsable va por encima
  de la venta.

Las parejas buscan el juego más parecido a lo que ya jugó: el mismo número en
otro sorteo (chance ↔ Astro), o el otro acumulado del mismo tipo (Chance
Millonario ↔ Doble Play, Baloto ↔ MiLoto).
"""
from app.flujos import astro, baloto, chance_millonario, doble_play, miloto
from app.flujos.motor import formatear_pesos
from app.tools.acumulados import acumulados_actuales

# Qué línea de `acumulados_actuales` corresponde a cada producto.
_ACUMULADO = {
    "chance_millonario": "CHANCE MILLONARIO",
    "doble_play": "DOBLEPLAY REGIONAL",
    "baloto": "BALOTO",
}


def _acumulado(producto: str) -> str | None:
    """La línea del acumulado, tal como la formatea la fuente, o None."""
    clave = _ACUMULADO.get(producto)
    if not clave:
        return None
    try:
        texto = acumulados_actuales()
    except Exception:
        return None
    for linea in texto.splitlines():
        if linea.lstrip("- ").upper().startswith(clave + ":") or linea.lstrip("- ").upper().startswith(clave + " "):
            return linea.lstrip("- ").strip()
    return None


def _numero_de(formulario: dict) -> str | None:
    numero = formulario.get("numero")
    if numero:
        return str(numero)
    apuestas = formulario.get("apuestas")
    if isinstance(apuestas, list) and apuestas and isinstance(apuestas[0], dict):
        return apuestas[0].get("numero")
    return None


def _opciones(producto: str, formulario: dict) -> list[tuple[str, str]]:
    """[(producto a ofrecer, gancho)] en orden de preferencia."""
    numero = _numero_de(formulario)
    # Chance Millonario también es de 4 cifras: si ya jugó un número de 4,
    # puede ser uno de sus 5.
    con_su_numero = (
        f", y puedes incluir tu mismo número {numero} como uno de los 5"
        if numero and len(numero) == 4 else ""
    )
    cm = (
        "chance_millonario",
        f"Chance Millonario: 2 loterías y 5 números de 4 cifras, valor fijo "
        f"{formatear_pesos(chance_millonario.VALOR_APUESTA)}{con_su_numero}",
    )
    if producto == "chance":
        opciones = []
        if numero and len(numero) == 4:
            opciones.append((
                "astro",
                f"Astro con el mismo número {numero} y el signo que quieras, desde "
                f"{formatear_pesos(astro.VALOR_MINIMO)} (sorteos Sol y Luna)",
            ))
        return opciones + [cm]
    if producto == "super_chance":
        return [cm]
    if producto == "astro":
        texto = f" con el mismo número {numero}" if numero else ""
        return [("chance", f"un chance tradicional{texto} en una lotería del día, desde $600")]
    if producto == "chance_millonario":
        return [(
            "doble_play",
            f"Doble Play Regional: también 2 loterías y 5 números de 4 cifras, "
            f"valor fijo {formatear_pesos(doble_play.VALOR_APUESTA)}",
        )]
    if producto in ("doble_play", "doble_play_regional"):
        return [cm]
    if producto == "baloto":
        return [("miloto", f"MiLoto, desde {formatear_pesos(miloto.VALOR_APUESTA)} la apuesta")]
    if producto == "miloto":
        return [("baloto", f"Baloto, {formatear_pesos(baloto.VALOR_BALOTO)} la apuesta")]
    return []


def sugerir(producto: str, formulario: dict, ofrecidas: list, compradas: set) -> tuple[str, str] | None:
    """(producto ofrecido, texto para el modelo) o None si no hay qué ofrecer."""
    for ofrecido, gancho in _opciones(producto, formulario):
        if ofrecido in ofrecidas or ofrecido in compradas:
            continue
        acumulado = _acumulado(ofrecido)
        cifra = f" Acumulado vigente: {acumulado}." if acumulado else ""
        return ofrecido, (
            "\nVENTA CRUZADA: después de cerrar, ofrécele en UNA frase, sin "
            f"presión y una sola vez: {gancho}.{cifra} Copia las cifras tal "
            "cual y no agregues otras: ni premios ni valores que no estén aquí "
            "(si quieres dar un premio, llama la calculadora). Si dice que no "
            "o no responde a eso, no vuelvas a ofrecerlo."
        )
    return None
