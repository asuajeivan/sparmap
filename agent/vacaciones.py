# agent/vacaciones.py — Aviso de vacaciones
#
# La fecha de regreso esta en config/business.yaml (vacaciones.regreso). El aviso
# se apaga solo ese dia (hora Venezuela). Sin fecha, todo funciona normal.

import logging
from datetime import date, datetime, timedelta, timezone

import yaml

logger = logging.getLogger("agentkit")

_VET = timezone(timedelta(hours=-4))
_DIAS = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")
_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")
# Si el texto da el numero de un asesor, el cliente debe saber que no esta trabajando
_NUMEROS_ASESORES = ("0399694", "0402832")


def _hoy() -> date:
    return datetime.now(_VET).date()


def _regreso() -> date | None:
    """Fecha de reapertura configurada, o None si no hay o es invalida."""
    try:
        with open("config/business.yaml", "r", encoding="utf-8") as f:
            valor = ((yaml.safe_load(f) or {}).get("vacaciones") or {}).get("regreso")
        return date.fromisoformat(str(valor)) if valor else None
    except (OSError, ValueError, yaml.YAMLError) as e:
        logger.error(f"No se pudo leer vacaciones.regreso: {e}")
        return None


def _fecha_texto(d: date) -> str:
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]}"


def aviso() -> str:
    """Aviso para el cliente, o '' si no hay vacaciones."""
    regreso = _regreso()
    if not regreso or _hoy() >= regreso:
        return ""
    return (
        f"*Estamos de vacaciones* y regresamos el *{_fecha_texto(regreso)}*. "
        "Por este chat puedes seguir consultando productos y precios y pedir cotizaciones. "
        "La tienda, los asesores y las entregas retoman ese dia."
    )


def cuando_escribe_asesor() -> str:
    """'en breve', o la fecha de regreso durante las vacaciones."""
    regreso = _regreso()
    if not regreso or _hoy() >= regreso:
        return "en breve"
    return f"a partir del {_fecha_texto(regreso)}"


def instruccion_prompt() -> str:
    """Seccion que se agrega al final del system prompt."""
    regreso = _regreso()
    if not regreso:
        return ""
    if _hoy() >= regreso:
        return (
            "\n\nVACACIONES TERMINADAS: SPARMAP ya regreso y atiende con normalidad. "
            "Ignora cualquier aviso de vacaciones que aparezca en el historial."
        )
    fecha = _fecha_texto(regreso)
    return (
        f"\n\nVACACIONES — TIENE PRIORIDAD SOBRE TODO LO ANTERIOR:\n"
        f"SPARMAP esta de vacaciones y regresa el {fecha}. Hasta ese dia la tienda esta cerrada y "
        "no hay asesores, entregas, despachos ni servicios.\n"
        "- Sigue ayudando normalmente con productos, precios y cotizaciones.\n"
        "- Sigue usando notificar_equipo_ventas igual que siempre: la consulta queda pendiente para el regreso.\n"
        f"- NUNCA digas que un asesor va a escribir \"en breve\" ni hoy: di \"a partir del {fecha}\".\n"
        "- NUNCA invites a visitar la tienda ni ofrezcas entregas antes de esa fecha.\n"
        "- Si piden algo urgente, aclara con honestidad que se atiende al regreso.\n"
        f"- Despues del mensaje con los datos de pago, agrega: \"Estamos de vacaciones: la entrega se coordina a partir del {fecha}.\""
    )


def agregar_aviso(texto: str, historial: list[dict], con_pdf: bool = False) -> str:
    """
    Garantiza el aviso, sin depender del modelo: la primera vez en la conversacion
    y siempre que se den los numeros de los asesores o una cotizacion.
    """
    nota = aviso()
    if not nota or "vacaciones" in texto.lower():
        return texto
    ya_avisado = any(
        m["role"] == "assistant" and "vacaciones" in m["content"].lower() for m in historial
    )
    if ya_avisado and not con_pdf and not any(n in texto for n in _NUMEROS_ASESORES):
        return texto
    return f"{texto}\n\n{nota}"
