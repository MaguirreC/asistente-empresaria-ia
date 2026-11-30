"""Llevar a la persona a pagar su carrito.

El agente arma las compras (`compras.py`) y el front las tiene en el evento
`carrito`. Cuando la persona dice que quiere pagar, el agente llama
`ir_a_pagar` y el front recibe el evento `pago`: agrega las compras al
carrito real de la web y abre el modal "Carrito de Compras", donde la persona
elige el medio de pago y confirma. **El agente nunca paga** (regla 7): este
módulo solo avisa que la persona pidió pagar.

Los límites del carrito de la web (`CartService` del front:
`facilisimo-frontend-ventas/src/app/core/services/cart/cart.service.ts`) se
revisan aquí también, para que el agente se lo diga a la persona en la
conversación en vez de que el front lo rechace después. Si cambian allá,
cambian aquí.
"""
from app.flujos.motor import formatear_pesos

MAX_PRODUCTOS = 5
MAX_VALOR = 5_000_000

IR_A_PAGAR = {
    "name": "ir_a_pagar",
    "description": (
        "Lleva todas las compras listas de la conversación al carrito de la "
        "web y le abre a la persona el modal para pagar. Llámala SOLO cuando "
        "la persona diga que quiere pagar o que ya terminó (\"eso es todo\", "
        "\"quiero pagar\", \"págalo\", \"sí, ya\" a tu pregunta de si desea "
        "pagar). No la llames por tu cuenta justo después de armar una compra: "
        "primero pregúntale si desea pagar ahora o agregar algo más. Tú no "
        "pagas: ella elige el medio de pago y confirma en el modal."
    ),
    "input_schema": {"type": "object", "properties": {}},
}
NOMBRE_IR_A_PAGAR = IR_A_PAGAR["name"]


def total_de(formulario: dict) -> int:
    """Lo que cuesta una compra, leído de su formulario. Cada producto lo
    nombra distinto (ver CONTRATO_FRONT.md § 7.4)."""
    for campo in ("valor_total", "valor"):
        if isinstance(formulario.get(campo), (int, float)):
            return int(formulario[campo])
    apuestas = formulario.get("apuestas")
    if isinstance(apuestas, dict):  # chance: {modalidad: pesos}
        return int(sum(apuestas.values()))
    if isinstance(apuestas, list):  # astro: [{numero, signo, valor}]
        return int(sum(a.get("valor", 0) for a in apuestas if isinstance(a, dict)))
    if isinstance(formulario.get("monto"), (int, float)):  # betplay
        return int(formulario["monto"])
    return 0


def preparar(formularios: list[dict], autenticado: bool) -> tuple[dict | None, str]:
    """(evento `pago` para el front o None, texto para el modelo)."""
    if not autenticado:
        return None, (
            "La persona no ha iniciado sesión y para pagar es necesario. Sus "
            "compras siguen listas (no se pierden). Dile en una frase que inicie "
            "sesión (o se registre) para pagar y ofrécele el botón con "
            "`ir_a_pantalla` (destino 'ingreso'). Cuando vuelva con sesión "
            "(\"Ya inicié sesión…\"), llama `ir_a_pagar` de nuevo, sin rearmar "
            "las compras."
        )
    if not formularios:
        return None, (
            "No hay compras listas en esta conversación. Pregúntale qué quiere "
            "jugar y ármalo con `preparar_compra` antes de llevarla a pagar."
        )
    total = sum(total_de(f) for f in formularios)
    if len(formularios) > MAX_PRODUCTOS:
        return None, (
            f"Hay {len(formularios)} compras y el carrito de la web admite "
            f"máximo {MAX_PRODUCTOS} por transacción. Explícaselo y pregúntale "
            f"cuáles paga primero; las demás quedan para una segunda compra."
        )
    if total > MAX_VALOR:
        return None, (
            f"Las compras suman {formatear_pesos(total)} y el máximo por "
            f"transacción es {formatear_pesos(MAX_VALOR)}. Explícaselo y "
            f"pregúntale qué quiere quitar o pagar en otra compra."
        )
    evento = {"total": total, "carrito": formularios}
    return evento, (
        f"Listo: se le abrió el carrito con {len(formularios)} compra(s) por "
        f"{formatear_pesos(total)}. Dile en una o dos frases que ahí elige el "
        f"medio de pago (saldo, pasarela o cupón) y confirma. NO digas que ya "
        f"pagó ni que la compra quedó hecha: eso pasa cuando ella confirme."
    )
