import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.config import SodimacFeatures
from app.main import app
from app.sodimac import OFFER, SEGMENT_PROMPT, SodimacAnalysis, SodimacChatService, SodimacRequest
from app.sodimac_catalog import StoreProduct
from app.sodimac_menu import CATEGORIES, MAIN_MENU_REPLY, category_context

OPERATOR_MENU = """👋 ¡Hola! Soy Sodi, tu asesor virtual de Sodimac Perú.
1 📱 Tecnología y entretenimiento
2 🧊 Línea blanca y cocina
3 🛋️ Muebles, organización y deco
4 🛠️ Herramientas y construcción
5 🏡 Patio y jardín
6 ☎️ Hablar con un asesor
7 📋 Menú principal
Puedes responder con el número o escribiendo el tipo de producto."""


@pytest.fixture
def chat():
    first = StoreProduct(
        nombre="Taladro Bosch 500W",
        url="https://www.sodimac.com.pe/sodimac-pe/articulo/123/taladro",
        precios=["Internet: S/ 129.90"],
        imagen="https://media.sodimac.com.pe/test",
        detalles=["Potencia: 500 W"],
    )
    catalog = SimpleNamespace(search=AsyncMock(return_value=[first]), details=AsyncMock(return_value=first))
    ai = SimpleNamespace(enabled=False)
    documents = SimpleNamespace(search=AsyncMock(), close=lambda: None)
    customers = SimpleNamespace(segment=AsyncMock())
    return SodimacChatService(catalog, ai, documents, customers, features=SodimacFeatures())


def history_step(history, message, response):
    return [
        *history,
        {"rol": "usuario", "contenido": message},
        {"rol": "asistente", "contenido": response.respuesta},
    ]


@pytest.mark.parametrize(
    "number,query",
    [
        ("1", "televisor Samsung 50 pulgadas"),
        ("2", "refrigeradora LG 300 litros"),
        ("3", "sofa de 3 cuerpos"),
        ("4", "taladro Bosch"),
        ("5", "parrilla a carbon"),
    ],
)
async def test_category_then_product_then_price_stock_and_details(chat, number, query):
    history = [{"rol": "asistente", "contenido": OPERATOR_MENU}]
    category = await chat.process(SodimacRequest(mensaje=number, historial=history))
    assert category.intencion == "SELECCIONAR_CATEGORIA"
    assert CATEGORIES[number].name in category.respuesta
    assert "¿Qué producto" in category.respuesta
    assert not category.es_transferencia and not category.es_despedida
    assert not category.regresar_menu_principal
    chat.catalog.search.assert_not_called()
    history = history_step(history, number, category)
    result = await chat.process(SodimacRequest(mensaje=query, historial=history))
    assert result.intencion == "BUSCAR_PRODUCTO"
    actual_query = chat.catalog.search.call_args.args[0]
    assert actual_query != number
    assert "ces" not in actual_query
    assert "Internet: S/ 129.90" in result.respuesta
    assert result.imagen
    assert OFFER in result.respuesta
    history = history_step(history, query, result)
    for followup, expected in [
        ("¿Y el precio?", "CONSULTAR_PRECIO"),
        ("tiene stock", "CONSULTAR_STOCK"),
        ("y las caracteristicas", "CONSULTAR_CARACTERISTICAS"),
    ]:
        result = await chat.process(SodimacRequest(mensaje=followup, historial=history))
        assert result.intencion == expected
        assert chat.catalog.search.call_args.args[0] == "taladro bosch 500w"
        if expected == "CONSULTAR_STOCK":
            assert "No puedo confirmar stock" in result.respuesta
        if expected == "CONSULTAR_CARACTERISTICAS":
            assert "Potencia: 500 W" in result.respuesta
        history = history_step(history, followup, result)
    chat.documents.search.assert_not_called()
    chat.customers.segment.assert_not_called()


@pytest.mark.parametrize(
    "message",
    ["7", "opción 7", "menú principal", "volver al menú principal", "quiero regresar al menú principal"],
)
async def test_main_menu_boolean_has_priority_over_old_product_history(chat, message):
    result = await chat.process(
        SodimacRequest(
            mensaje=message,
            historial=[
                {"rol": "asistente", "contenido": "*1. Taladro Bosch*\n" + OFFER},
            ],
        )
    )
    payload = result.model_dump(by_alias=True)
    assert payload["regresarMenuPrincipal"] is True
    assert payload["esTransferencia"] is False
    assert payload["esDespedida"] is False
    assert payload["intencion"] == "MENU_PRINCIPAL"
    chat.catalog.search.assert_not_called()


@pytest.mark.parametrize("message", ["6", "opción 6", "quiero hablar con un asesor"])
async def test_six_transfers_without_search(chat, message):
    result = await chat.process(SodimacRequest(mensaje=message))
    assert result.es_transferencia is True
    assert not result.es_despedida and not result.regresar_menu_principal
    chat.catalog.search.assert_not_called()


async def test_number_selects_product_instead_of_category_after_listing(chat):
    result = await chat.process(
        SodimacRequest(
            mensaje="2",
            historial=[
                {
                    "rol": "asistente",
                    "contenido": "*1. Taladro Bosch 500W*\n\n*2. Taladro Dewalt 20V*\n\n" + OFFER,
                },
            ],
        )
    )
    assert result.intencion == "CONSULTAR_CARACTERISTICAS"
    chat.catalog.search.assert_awaited_once_with("Taladro Dewalt 20V")
    chat.catalog.details.assert_awaited_once()


async def test_nonexistent_product_number_does_not_change_category(chat):
    result = await chat.process(
        SodimacRequest(
            mensaje="5",
            historial=[
                {"rol": "asistente", "contenido": "*1. Taladro Bosch*\n" + OFFER},
            ],
        )
    )
    assert result.intencion == "ACLARACION_REQUERIDA"
    chat.catalog.search.assert_not_called()


@pytest.mark.parametrize("message", ["0", "8", "9"])
async def test_invalid_menu_number_is_not_sent_to_catalog(chat, message):
    result = await chat.process(SodimacRequest(mensaje=message))
    assert result.intencion == "ACLARACION_REQUERIDA"
    chat.catalog.search.assert_not_called()


@pytest.mark.parametrize(
    "message",
    [
        "como puedo inscribirme al CES",
        "beneficios del CES",
        "mi segmento DNI 00123456",
        "quiero saber mi categoría",
        "mi nivel",
        "mi segmento",
    ],
)
async def test_paused_features_never_query_databases_or_products(chat, message):
    result = await chat.process(SodimacRequest(mensaje=message))
    assert result.intencion == "ACLARACION_REQUERIDA"
    assert "Por ahora" in result.respuesta
    chat.documents.search.assert_not_called()
    chat.customers.segment.assert_not_called()
    chat.catalog.search.assert_not_called()


async def test_pending_old_document_request_stays_paused(chat):
    await chat.process(
        SodimacRequest(
            mensaje="00123456",
            historial=[
                {"rol": "asistente", "contenido": SEGMENT_PROMPT},
            ],
        )
    )
    chat.customers.segment.assert_not_called()
    chat.catalog.search.assert_not_called()


@pytest.mark.parametrize("message", ["taladro Black Decker", "pintura oro", "refrigeradora plata"])
async def test_paused_ces_does_not_capture_product_brands_or_colors(chat, message):
    result = await chat.process(SodimacRequest(mensaje=message))
    assert result.intencion == "BUSCAR_PRODUCTO"
    chat.catalog.search.assert_awaited_once()
    chat.documents.search.assert_not_called()


async def test_ai_still_cannot_access_paused_document_database(chat):
    chat.ai = SimpleNamespace(
        enabled=True,
        model="test",
        _history=lambda h: [],
        client=SimpleNamespace(
            responses=SimpleNamespace(
                parse=AsyncMock(
                    return_value=SimpleNamespace(
                        output_parsed=SodimacAnalysis(
                            destino="documento", consulta="beneficios CES", intencion="CONSULTAR_DOCUMENTO"
                        ),
                    )
                )
            )
        ),
    )
    response = await chat.process(SodimacRequest(mensaje="qué ventajas tiene el club"))
    assert response.intencion == "ACLARACION_REQUERIDA"
    chat.documents.search.assert_not_called()


async def test_category_context_is_in_ai_input(chat):
    chat.ai = SimpleNamespace(
        enabled=True,
        model="test",
        _history=lambda items: [{"role": h.openai_role(), "content": h.contenido} for h in items],
        client=SimpleNamespace(
            responses=SimpleNamespace(
                parse=AsyncMock(
                    return_value=SimpleNamespace(
                        output_parsed=SodimacAnalysis(
                            destino="aclaracion", consulta="", intencion="ACLARACION_REQUERIDA"
                        ),
                    )
                )
            )
        ),
    )
    await chat.process(
        SodimacRequest(
            mensaje="Samsung",
            historial=[
                {"rol": "asistente", "contenido": CATEGORIES["1"].prompt},
            ],
        )
    )
    last = chat.ai.client.responses.parse.call_args.kwargs["input"][-1]
    assert json.loads(last["content"])["categoria"] == CATEGORIES["1"].name
    chat.catalog.search.assert_not_called()


def test_feature_flags_default_to_disabled(monkeypatch):
    monkeypatch.setattr("app.config._environment", dict)
    assert SodimacFeatures.load() == SodimacFeatures(False, False)
    monkeypatch.setattr(
        "app.config._environment",
        lambda: {
            "SODIMAC_CES_ENABLED": "true",
            "SODIMAC_SEGMENT_ENABLED": "true",
        },
    )
    assert SodimacFeatures.load() == SodimacFeatures(True, True)


async def test_returning_to_main_menu_resets_old_product_context(chat):
    await chat.process(
        SodimacRequest(
            mensaje="1",
            historial=[
                {"rol": "asistente", "contenido": "*1. Taladro Bosch*"},
                {"rol": "usuario", "contenido": "7"},
                {"rol": "asistente", "contenido": MAIN_MENU_REPLY},
            ],
        )
    )
    chat.catalog.search.assert_not_called()
    assert category_context([]) == ""


def test_boolean_is_exposed_by_endpoint_and_original_chat_schema_unchanged(chat):
    with TestClient(app) as client:
        app.state.sodimac_service = chat
        payload = client.post("/api/chatsodimac", json={"mensaje": "7", "historial": []}).json()
        assert payload["regresarMenuPrincipal"] is True
        assert payload["esDespedida"] is False
        payload = client.post("/api/chatsodimac", json={"mensaje": "6"}).json()
        assert payload["regresarMenuPrincipal"] is False
        assert payload["esTransferencia"] is True
        schema = client.get("/openapi.json").json()
        assert "regresarMenuPrincipal" not in schema["components"]["schemas"]["ChatResponse"]["properties"]


async def test_explicit_category_name_switches_category_after_product_listing(chat):
    response = await chat.process(
        SodimacRequest(
            mensaje="Herramientas y construcción",
            historial=[
                {"rol": "asistente", "contenido": "*1. Televisor Samsung*\n" + OFFER},
            ],
        )
    )
    assert response.intencion == "SELECCIONAR_CATEGORIA"
    assert CATEGORIES["4"].name in response.respuesta
    chat.catalog.search.assert_not_called()


async def test_category_number_does_not_select_a_legacy_ces_bullet(chat):
    response = await chat.process(
        SodimacRequest(
            mensaje="1",
            historial=[
                {"rol": "asistente", "contenido": "📌 Programa CES\n\n• Beneficios especiales"},
            ],
        )
    )
    assert response.intencion == "SELECCIONAR_CATEGORIA"
    chat.catalog.search.assert_not_called()


@pytest.mark.parametrize(
    "message", ["7 📋 Menú principal", "6 ☎️ Hablar con un asesor", "1 📱 Tecnología y entretenimiento"]
)
async def test_menu_label_including_emoji_is_understood(chat, message):
    response = await chat.process(SodimacRequest(mensaje=message))
    expected = {"7": "MENU_PRINCIPAL", "6": "TRANSFERENCIA", "1": "SELECCIONAR_CATEGORIA"}
    assert response.intencion == expected[message[0]]
    chat.catalog.search.assert_not_called()


async def test_invalid_number_with_option_prefix_does_not_search(chat):
    response = await chat.process(SodimacRequest(mensaje="opción 8"))
    assert response.intencion == "ACLARACION_REQUERIDA"
    chat.catalog.search.assert_not_called()
