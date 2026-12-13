# Librería oficial de Venti para Python

Acceso a la [API de Venti](https://docs.ventipay.com/) desde aplicaciones Python, con tipos, reintentos seguros y verificación de webhooks.

- Cliente síncrono y cliente asíncrono (`asyncio` y `trio`), con los mismos recursos y métodos.
- Parámetros y respuestas con tipos, para tu editor y para `mypy` o `pyright`.
- Requiere Python 3.10 o superior.

## Instalación

```bash
pip install ventipay
# o
uv add ventipay
```

## Inicio

Crea el cliente con tu API Key. La obtienes en el [Dashboard](https://dashboard.ventipay.com/) y puede ser de modo [live o test](https://docs.ventipay.com/reference/modes).

```python
from ventipay import VentiPay

venti = VentiPay("key_test_...")
```

La API Key es secreta: úsala solo en tu servidor y nunca en código que llegue al navegador.

## Recursos y acciones

Cada recurso de la API es una propiedad del cliente y cada acción es un método. Los nombres siguen la [Referencia de API](https://docs.ventipay.com/reference): `retrieve`, `list`, `create`, `update`, `delete` y las acciones propias de cada recurso.

```python
checkout = venti.checkouts.create(
    currency="clp",
    items=[{"name": "Pedido #1042", "unit_price": 19990, "quantity": 1}],
    success_url="https://tu-tienda.cl/gracias",
)

print(checkout["id"], checkout["url"])
```

Los parámetros de la operación se entregan por nombre. Los métodos que actúan sobre un objeto reciben además su ID como primer argumento.

```python
payment = venti.payments.retrieve("pay_...")
refund = venti.payments.refund("pay_...", amount=5000)
```

La respuesta es el objeto que entrega la API, como un diccionario: se lee con `checkout["id"]` y se puede guardar o serializar tal como viene. Un campo que la API puede omitir se lee con `checkout.get("customer")`.

Las operaciones de la referencia que requieren la sesión de un cliente o de un usuario del dashboard no están en la librería: no se pueden llamar con una API Key.

### Expandir objetos relacionados

Muchos objetos hacen referencia a otros por ID. Con `expand` la respuesta trae el objeto completo en lugar de solo su ID. Está disponible en las operaciones que lo documentan en la referencia, tanto de lectura como de escritura.

```python
checkout = venti.checkouts.retrieve("chk_...", expand=["customer"])

customer = checkout.get("customer")
if customer:
    print(customer["email"])
```

## Listas y paginación

Una lista se entrega por páginas de hasta 200 objetos (10 por defecto). El método `list` devuelve la primera página, que se puede usar de tres formas.

Una página:

```python
page = venti.customers.list(limit=50)

print(len(page.data), page.has_more)
```

Todos los objetos, pidiendo las páginas siguientes a medida que se recorren:

```python
for customer in venti.customers.list(limit=100):
    print(customer["email"])
```

Una lista con un máximo definido por ti:

```python
customers = venti.customers.list(limit=200).to_list(limit=1000)
```

Una lista iniciada con `ending_before` se recorre en sentido contrario, hacia el inicio.

## Cliente asíncrono

`AsyncVentiPay` tiene los mismos recursos y métodos, y cada llamada se espera con `await`. Funciona con `asyncio` y con `trio`.

```python
import asyncio

from ventipay import AsyncVentiPay


async def main() -> None:
    async with AsyncVentiPay("key_test_...") as venti:
        checkout = await venti.checkouts.retrieve("chk_...")
        print(checkout["status"])

        page = await venti.customers.list(limit=50)
        print(len(page.data), page.has_more)

        async for customer in venti.customers.list(limit=100):
            print(customer["email"])

        customers = await venti.customers.list().to_list(limit=1000)
        print(len(customers))


asyncio.run(main())
```

## Reintentos e idempotencia

La librería reintenta por ti las solicitudes que no alcanzaron a ejecutarse: errores de red, tiempos de espera agotados y respuestas `429`, `502`, `503` y `504`. Una lectura (`GET`) se reintenta además ante cualquier otro error del servidor (`5xx`), porque repetirla no cambia nada. Lo hace hasta 2 veces, esperando cada vez un poco más.

Para que reintentar una escritura sea seguro, cada `POST`, `PUT` y `DELETE` se envía con una clave de idempotencia (`Idempotency-Key`). La API ejecuta la operación una sola vez por clave y, ante un reintento, devuelve la respuesta original en vez de crear un segundo cobro.

Si tu propio sistema puede repetir una operación, por ejemplo al reprocesar un pedido después de una caída, entrega tú la clave:

```python
checkout = venti.checkouts.create(
    currency="clp",
    items=[{"name": "Pedido #1042", "unit_price": 19990, "quantity": 1}],
    request_options={"idempotency_key": "pedido-1042"},
)
```

Ten presente que:

- Una clave vale por 24 horas y pertenece a una sola solicitud. Reutilizarla con otros parámetros responde `idempotency_key_reused`.
- Las respuestas con error también quedan guardadas. Si una solicitud falló y quieres intentarla de nuevo, usa una clave nueva.
- Un cargo rechazado o un parámetro inválido no se reintentan: son la respuesta de la API.

## Configuración

```python
venti = VentiPay(
    "key_test_...",
    base_url="https://api.ventipay.com/v1",  # el servidor; este es el valor por defecto
    timeout=30,  # segundos por intento; 60 por defecto, 0 para no limitar
    max_retries=3,  # reintentos; 2 por defecto, 0 para desactivarlos
    app_info={"name": "mi-plugin", "version": "1.2.0"},  # identifica tu integración
)
```

`timeout`, `max_retries`, `idempotency_key` y `headers` también se pueden indicar por solicitud, con `request_options` en cualquier método.

```python
payment = venti.payments.retrieve("pay_...", request_options={"timeout": 5, "max_retries": 0})
```

`timeout` es el tiempo máximo de cada intento. `AsyncVentiPay` abandona el intento apenas se cumple. `VentiPay` limita cada espera de red (conectar, que la respuesta empiece, que llegue cada parte) y abandona una respuesta que sigue llegando pasado el límite, por lo que un intento lento puede terminar algo después.

La librería usa [httpx](https://www.python-httpx.org/), que lee las variables `HTTP_PROXY`, `HTTPS_PROXY` y `NO_PROXY`. Si necesitas otra configuración de red, entrega tu propio cliente con `http_client` (un `httpx.Client`, o un `httpx.AsyncClient` para `AsyncVentiPay`). El tiempo de espera es siempre el de la librería (`timeout`), no el de ese cliente.

El cliente mantiene conexiones abiertas para reutilizarlas. Crea uno y compártelo en tu aplicación; si necesitas cerrarlo, usa `venti.close()` o un bloque `with` (`await venti.aclose()` o `async with` en `AsyncVentiPay`).

## Errores

Cuando la API responde con un error, el método lanza una subclase de `VentiPayError`.

```python
from ventipay import VentiPayChargeError, VentiPayError, VentiPayInvalidError

try:
    venti.payments.authorize("pay_...", payment_method_id="pm_...")
except VentiPayChargeError as error:
    print("Cargo rechazado:", error.code)  # insufficient_funds, card_limit_exceeded, ...
except VentiPayInvalidError as error:
    print("Solicitud inválida:", error.code, error.detail)
except VentiPayError as error:
    print(error.status, error.type, error.request_id)
```

| Clase | Cuándo ocurre |
|---|---|
| `VentiPayAuthError` | La API Key falta, no es válida, expiró o no tiene el permiso necesario. |
| `VentiPayInvalidError` | Un parámetro no es válido o el estado del objeto no permite la operación. |
| `VentiPayNotFoundError` | El objeto no existe. Es también un `VentiPayInvalidError`. |
| `VentiPayRequestError` | La solicitud era válida pero no pudo completarse. |
| `VentiPayChargeError` | Un cargo fue rechazado. `code` trae el motivo. |
| `VentiPayIdempotencyError` | La clave de idempotencia está en uso por una solicitud que aún no responde. |
| `VentiPayRateLimitError` | Demasiadas solicitudes en poco tiempo. |
| `VentiPayUnknownError` | Algo falló en Venti, o la respuesta no es JSON. |
| `VentiPayConnectionError` | No se pudo conectar con la API. `VentiPayTimeoutError` es el caso en que no respondió a tiempo. |
| `VentiPaySignatureVerificationError` | La firma de un webhook no corresponde a su contenido. |

Una respuesta de error que no trae el formato de la API, como la página de un proxy, se clasifica por su estado HTTP: `401` y `403` como `VentiPayAuthError`, `404` como `VentiPayNotFoundError`, `409` como `VentiPayIdempotencyError`, `429` como `VentiPayRateLimitError`, cualquier otro `4xx` como `VentiPayInvalidError` y el resto como `VentiPayUnknownError`.

Cada error incluye:

- `code`: el código del error. Es el valor para decidir qué hacer en tu código.
- `message`: la descripción que entrega la API, en español.
- `type`, `status`, `detail`, `messages`: el tipo de error, el estado HTTP y, cuando aplica, el detalle por campo.
- `request_id`: el identificador de la solicitud. Inclúyelo si escribes a soporte.

## Webhooks

Venti firma cada webhook con el secreto de tu endpoint y envía la firma en el encabezado `venti-signature`. `construct_event` verifica la firma y entrega el evento.

La verificación necesita el cuerpo tal como llegó, antes de convertirlo desde JSON. Con Flask:

```python
import os

from flask import Flask, request
from ventipay import VentiPay, VentiPaySignatureVerificationError

venti = VentiPay(os.environ["VENTI_API_KEY"])
app = Flask(__name__)


@app.post("/webhooks/venti")
def venti_webhook():
    try:
        event = venti.webhooks.construct_event(
            request.get_data(),
            request.headers.get("venti-signature"),
            os.environ["VENTI_WEBHOOK_SECRET"],
        )
    except VentiPaySignatureVerificationError:
        return "Firma inválida", 400

    if event["type"] == "checkout.paid":
        ...  # event["data"] es el objeto del evento
    return "", 200
```

Con FastAPI el cuerpo es `await request.body()` y lo demás es igual.

Un webhook con más de 5 minutos de antigüedad se rechaza. Puedes cambiar ese margen con `tolerance=segundos`.

Para probar tu endpoint sin esperar un evento real, `venti.webhooks.generate_test_header(body, secret)` genera un encabezado válido para el cuerpo que le entregues.

## Archivos

Las operaciones que reciben archivos los aceptan como bytes, como un archivo abierto en modo binario, como una ruta (`pathlib.Path`) o como una tupla con su nombre.

```python
from pathlib import Path

venti.disputes.upload_evidence(
    "dp_...",
    files=[Path("boleta.pdf"), ("guia-de-despacho.pdf", despacho_en_bytes)],
)
```

## Datos de la respuesta HTTP

`last_response` entrega los datos de la respuesta HTTP en la que llegó un objeto:

```python
from ventipay import last_response

customer = venti.customers.retrieve("cus_...")
response = last_response(customer)

response.status  # 200
response.request_id  # identificador de la solicitud
response.idempotent_replayed  # True si es la respuesta guardada de una solicitud anterior
```

En una lista, la página los trae en `page.last_response`.

## Tipos

La librería incluye sus tipos: parámetros y respuestas de cada operación, errores y opciones. Se generan desde la especificación OpenAPI de la API, por lo que corresponden a lo que la API recibe y entrega.

Las respuestas y los parámetros son diccionarios con tipo (`TypedDict`). Tu editor completa sus campos, y `mypy` o `pyright` avisan de un campo que no existe o de un parámetro mal escrito.

```python
from ventipay import types


def total(checkout: types.Checkout) -> int:
    return checkout["amount"]


params: types.CheckoutsCreateParams = {
    "currency": "clp",
    "items": [{"name": "Pedido #1042", "unit_price": 19990, "quantity": 1}],
}
checkout = venti.checkouts.create(**params)
```

## Desarrollo

Los recursos y sus tipos (`src/ventipay/_resources.py` y `src/ventipay/types.py`) se generan desde `openapi/venti.json`, la especificación que publica la API. No se editan a mano.

El proyecto usa [uv](https://docs.astral.sh/uv/).

```bash
curl -o openapi/venti.json https://api.ventipay.com/openapi/venti.json # actualiza la especificación
uv run python scripts/generate.py   # regenera los recursos y sus tipos
uv run python scripts/node_names.py ../ventipay-node # actualiza los nombres que deben tener los métodos
uv run ruff check . && uv run ruff format --check .
uv run pyright && uv run mypy
uv run pytest
uv build                            # genera dist/ (wheel y sdist)
```

Los nombres de los métodos salen de las rutas de la API y son los mismos de la [librería para Node.js](https://github.com/ventipay/ventipay-node), en `snake_case`. Una prueba los compara con `tests/fixtures/names.json`, que `scripts/node_names.py` escribe con el generador de esa librería a partir de `openapi/venti.json`.

## Soporte

- [Documentación de la API](https://docs.ventipay.com/)
- [Reportar un problema](https://github.com/ventipay/ventipay-python/issues)
