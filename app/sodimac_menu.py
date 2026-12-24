"""Sodimac's WhatsApp menu and category context (no remote calls)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.intent import normalize

MAIN_MENU_REPLY = "📋 Volvemos al menú principal."


@dataclass(frozen=True)
class Category:
    name: str
    emoji: str
    examples: str

    @property
    def prompt(self) -> str:
        return (
            f"{self.emoji} Elegiste *{self.name}*.\n\n"
            f"¿Qué producto estás buscando? Puedes decirme el tipo, marca o modelo. "
            f"Por ejemplo: {self.examples}."
        )


CATEGORIES = {
    "1": Category("Tecnología y entretenimiento", "📱", "televisor, audífonos o parlante"),
    "2": Category("Línea blanca y cocina", "🧊", "refrigeradora, cocina o microondas"),
    "3": Category("Muebles, organización y deco", "🛋️", "sofá, estante o cortinas"),
    "4": Category("Herramientas y construcción", "🛠️", "taladro, cemento o pintura"),
    "5": Category("Patio y jardín", "🏡", "parrilla, maceta o cortadora de césped"),
}


def _command_text(message: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", normalize(message)).split())


def numeric_option(message: str) -> str | None:
    match = re.fullmatch(
        r"(?:(?:opcion|numero|elijo|opcion numero|el|producto)\s+)?(\d{1,2})",
        _command_text(message),
    )
    return match[1] if match else None


def menu_option(message: str) -> str | None:
    text = _command_text(message)
    number = numeric_option(message)
    if number in {*CATEGORIES, "6", "7"}:
        return number
    for number, category in CATEGORIES.items():
        label = _command_text(category.name)
        if text == label or text == f"{number} {label}":
            return number
    for number, label in {"6": "hablar con un asesor", "7": "menu principal"}.items():
        if text == f"{number} {label}":
            return number
    return None


def wants_main_menu(message: str) -> bool:
    text = _command_text(message)
    return bool(
        re.fullmatch(
            r"(?:(?:quiero |deseo )?(?:volver|regresar|ir|retornar)(?: al| a el)? )?"
            r"(?:el )?menu principal(?: por favor)?",
            text,
        )
    )


def product_names(message: str) -> list[str]:
    if message.startswith("📌 "):
        return []
    return re.findall(r"^(?:• |\*\d+\. )([^\n]+?)\*?$", message, re.MULTILINE)


def category_context(history) -> str:
    for item in reversed(history):
        if item.openai_role() != "assistant":
            continue
        if item.contenido == MAIN_MENU_REPLY:
            break
        for category in CATEGORIES.values():
            if item.contenido == category.prompt:
                return category.name
    return ""
