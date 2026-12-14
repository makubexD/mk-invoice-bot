"""``GET /google/callback``: the only public page of the chat sign-in (R-K42).

It reads three query values, caps them and hands them on. It answers with a fixed page: nothing
Google sent, and no exception, is ever written into it.
"""

from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from invoicebot.ops.google_signin import Outcome

PATH = "/google/callback"
#: The longest ``code``, ``state`` or ``error`` that is read; Google's are far shorter.
MAX_VALUE_CHARS = 2048

#: Each outcome's page: status and the one sentence it says (mock-ups 3 and 4).
_PAGES = {
    Outcome.CONNECTED: (200, "Listo. Ya puedes cerrar esta ventana y volver al chat."),
    Outcome.UNUSABLE: (410, "Este enlace ya no sirve. Pide otro en el chat."),
    Outcome.BUSY: (503, "Hay muchas visitas. Vuelve a cargar la página en un momento."),
    Outcome.EXPIRED: (410, "Este enlace venció. Pide otro en el chat."),
    Outcome.DENIED: (200, "No se dio el permiso. Vuelve al chat para intentarlo otra vez."),
    Outcome.WRONG_ACCOUNT: (403, "Esa cuenta no es la esperada. Vuelve al chat para intentarlo otra vez."),
    Outcome.NO_GRANT: (403, "Google no entregó el permiso. Vuelve al chat para intentarlo otra vez."),
    Outcome.FAILED: (502, "No pude completar esto. Vuelve al chat para intentarlo otra vez."),
}
#: Nothing may keep the page or pass its address on: the address carries the code.
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'",
    "X-Content-Type-Options": "nosniff",
}

#: ``(state, code, error)`` to how it ended.
Finish = Callable[[str, str, str], Awaitable[Outcome]]


def google_callback_router(finish: Finish) -> APIRouter:
    """Build the router that passes a callback on to ``finish``."""
    router = APIRouter()

    @router.get(PATH)
    async def callback(request: Request) -> HTMLResponse:
        # Read by hand: a validation error would answer with the value it refused.
        values = [request.query_params.get(name, "") for name in ("state", "code", "error")]
        if any(len(value) > MAX_VALUE_CHARS for value in values):
            return _page(400, "Este enlace ya no sirve. Pide otro en el chat.")
        return _page(*_PAGES[await finish(*values)])

    return router


def _page(status: int, sentence: str) -> HTMLResponse:
    body = (
        '<!doctype html><html lang="es"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width">'
        f"<title>Google</title><p>{sentence}</p></html>"
    )
    return HTMLResponse(body, status_code=status, headers=_HEADERS)
