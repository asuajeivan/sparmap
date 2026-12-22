# agent/escalamiento.py — Identidad del agente y aviso al equipo de ventas
#
# Cuando el agente no puede resolver una consulta (producto no encontrado,
# agotado, asesoria tecnica, el cliente pide un vendedor, etc.) no basta con
# darle los numeros al cliente: tambien se le avisa por WhatsApp a un vendedor
# para que tome el caso. Los vendedores se asignan por turnos (round-robin).

import os
import re
import time
import logging
import unicodedata
from itertools import cycle

from agent.vacaciones import cuando_escribe_asesor

logger = logging.getLogger("agentkit")

# ── Identidad del agente ─────────────────────────────────────────────────────

NOMBRE_AGENTE = os.getenv("AGENTE_NOMBRE", "Chispa").strip() or "Chispa"

PRESENTACION = (
    f"Soy *{NOMBRE_AGENTE}*, el asistente virtual (inteligencia artificial) de "
    "*SPARMAP, C.A.* Te respondo al instante, y si hace falta te paso con "
    "uno de nuestros asesores."
)

# ── Vendedores ───────────────────────────────────────────────────────────────

# Formato: "584120399694,584120402832" (solo digitos, con codigo de pais)
_VENDEDORES = [
    t.strip().replace("+", "").replace("-", "").replace(" ", "")
    for t in os.getenv("VENDEDORES_TELEFONOS", "584120399694,584120402832").split(",")
    if t.strip()
]
_turno = cycle(_VENDEDORES) if _VENDEDORES else None

# Evita avisar varias veces por el mismo cliente en poco tiempo
_VENTANA_DEDUP_SEG = 30 * 60
_ultimo_aviso: dict[str, tuple[float, str]] = {}  # telefono_cliente → (timestamp, vendedor)


def _formatear_numero(numero: str) -> str:
    """'584120399694' → '+58 412-0399694'."""
    if len(numero) == 12 and numero.startswith("58"):
        return f"+58 {numero[2:5]}-{numero[5:]}"
    return f"+{numero}"


async def notificar_equipo_ventas(
    telefono_cliente: str,
    consulta: str,
    motivo: str,
    cliente_nombre: str = "",
) -> dict:
    """
    Envia un aviso por WhatsApp a un vendedor (por turnos) con la consulta
    que el agente no pudo resolver. Retorna el vendedor asignado.
    """
    if not _turno:
        logger.warning("VENDEDORES_TELEFONOS vacio — no se pudo escalar la consulta")
        return {"exito": False, "error": "No hay vendedores configurados."}

    cliente = (telefono_cliente or "").split("@")[0]
    ahora = time.time()

    # Si ya se aviso hace poco por este cliente, reutilizar el mismo vendedor
    previo = _ultimo_aviso.get(cliente)
    vendedor = previo[1] if previo and ahora - previo[0] < _VENTANA_DEDUP_SEG else next(_turno)

    texto = (
        "*Consulta para atender* (asignada por el agente virtual)\n\n"
        f"*Cliente:* {cliente_nombre or 'Sin nombre'}\n"
        f"*WhatsApp:* +{cliente}\n"
        f"*Motivo:* {motivo}\n"
        f"*Consulta:* {consulta}\n\n"
        f"Escribele directo: https://wa.me/{cliente}"
    )

    from agent.providers import obtener_proveedor
    try:
        enviado = await obtener_proveedor().enviar_mensaje(vendedor, texto)
    except Exception as e:
        logger.error(f"Error notificando al vendedor {vendedor}: {e}")
        enviado = False

    if not enviado:
        return {"exito": False, "error": "No se pudo avisar al vendedor."}

    _ultimo_aviso[cliente] = (ahora, vendedor)
    logger.info(f"Consulta de {cliente} escalada al vendedor {vendedor} ({motivo})")
    return {
        "exito": True,
        "datos": {"asesor_asignado": _formatear_numero(vendedor)},
        "mensaje": (
            f"El asesor ya fue notificado y contactara al cliente {cuando_escribe_asesor()}. El cliente aun NO ha visto "
            "ningun texto tuyo de este turno: escribe ahora la respuesta completa."
        ),
    }


# ── Garantia de aviso ────────────────────────────────────────────────────────

# Frases con las que el modelo afirma que un asesor ya esta al tanto del caso.
# "nos pondremos en contacto" (texto de pago de las cotizaciones) NO cuenta.
_PROMESA_AVISO = re.compile(
    r"\b(?:"
    r"(?:le|les) (?:pase|avise|notifique|informe)"
    r"|pase tu (?:consulta|solicitud|caso)"
    r"|(?:fue|fueron|esta|estan|quedo) (?:notificad|avisad|escalad|informad)[oa]s?"
    r"|(?:te|se) (?:va|van) a (?:escribir|contactar|llamar|comunicar|poner en contacto)"
    r"|te (?:escribira|contactara|llamara)n?"
    r"|se (?:comunican|comunicaran?|pondran?) (?:en contacto )?contigo"
    r"|se pondran? en contacto"
    r"|para que te (?:escriba|contacte|llame)n?"
    r")\b"
)

_HERRAMIENTAS_BUSQUEDA = {"buscar_producto", "obtener_catalogo"}

_AVISO_FALLIDO = (
    "No pude resolver tu consulta por aqui ni avisarle a un asesor en este momento. "
    "Escribeles directo y te atienden:\n"
    "*Asesor 1:* +58 412-0399694\n"
    "*Asesor 2:* +58 412-0402832"
)


def promete_aviso(texto: str) -> bool:
    """True si el texto le dice al cliente que un asesor ya fue avisado o lo va a contactar."""
    sin_acentos = "".join(
        c for c in unicodedata.normalize("NFKD", texto.lower()) if not unicodedata.combining(c)
    )
    return bool(_PROMESA_AVISO.search(sin_acentos))


def _aviso_reciente(telefono_cliente: str) -> bool:
    previo = _ultimo_aviso.get((telefono_cliente or "").split("@")[0])
    return bool(previo) and time.time() - previo[0] < _VENTANA_DEDUP_SEG


class SeguimientoTurno:
    """
    Registra las herramientas usadas en un turno y, antes de responder, garantiza
    que lo que se le dice al cliente sobre el asesor sea cierto:
      - ninguna busqueda dio resultados, o el texto promete un asesor, y nadie
        fue avisado → se avisa desde aqui
      - se aviso pero el texto final no lo menciona → se completa
      - no se pudo avisar → se dan los numeros en vez de una promesa falsa
    """

    def __init__(self, telefono: str, mensaje: str):
        self.telefono = telefono or ""
        self.mensaje = mensaje
        self.busquedas = 0
        self.con_resultados = 0
        self.aviso: dict | None = None  # resultado de notificar_equipo_ventas
        self.texto_previo = ""          # texto que acompano a la llamada de aviso

    def registrar(self, nombre: str, resultado: dict, texto: str = ""):
        if nombre in _HERRAMIENTAS_BUSQUEDA:
            self.busquedas += 1
            if resultado.get("exito") and resultado.get("datos"):
                self.con_resultados += 1
        elif nombre == "notificar_equipo_ventas":
            # Un aviso exitoso no se pisa con un reintento fallido
            if not (self.aviso and self.aviso.get("exito")):
                self.aviso = resultado
            self.texto_previo = texto.strip() or self.texto_previo

    async def cerrar(self, texto: str) -> str:
        """Retorna el texto final para el cliente, avisando al equipo si hacia falta."""
        sin_resultados = self.busquedas > 0 and self.con_resultados == 0
        promete = promete_aviso(texto)

        if self.aviso is None:
            if not sin_resultados and not (promete and not _aviso_reciente(self.telefono)):
                return texto
            logger.warning(f"El modelo no aviso al equipo por {self.telefono} — se avisa desde el codigo")
            self.aviso = await notificar_equipo_ventas(
                self.telefono, self.mensaje,
                "busqueda sin resultados" if sin_resultados else "otro",
            )

        if not self.aviso.get("exito"):
            return _AVISO_FALLIDO if promete else f"{texto}\n\n{_AVISO_FALLIDO}"
        if promete:
            return texto
        if promete_aviso(self.texto_previo):
            return f"{self.texto_previo}\n\n{texto}"
        asesor = self.aviso["datos"]["asesor_asignado"]
        return f"Ya le pase tu consulta a nuestro asesor (*{asesor}*), que te va a escribir {cuando_escribe_asesor()}.\n\n{texto}"


# ── Definicion de herramienta para el modelo (formato Claude) ───────────────

HERRAMIENTA_NOTIFICAR = {
    "name": "notificar_equipo_ventas",
    "description": (
        "Avisa por WhatsApp a un vendedor de SPARMAP para que contacte al cliente. "
        "USALA SIEMPRE que no puedas resolver la consulta: producto no encontrado o agotado, "
        "asesoria tecnica, servicios de ingenieria/instalaciones, el cliente pide hablar con "
        "una persona, reclamos, o cualquier tema fuera de tu alcance. "
        "El telefono del cliente se agrega solo. Devuelve el numero del asesor asignado."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "consulta": {
                "type": "string",
                "description": "Resumen claro de lo que el cliente necesita (ej: 'Contactor 12A', 'prensa estopa 1/2')",
            },
            "motivo": {
                "type": "string",
                "description": "Por que se escala: 'producto no encontrado', 'producto agotado', 'asesoria tecnica', 'pide vendedor', 'otro'",
            },
            "cliente_nombre": {
                "type": "string",
                "description": "Nombre del cliente si se conoce",
            },
        },
        "required": ["consulta", "motivo"],
    },
}
