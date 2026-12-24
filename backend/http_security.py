"""Cabeceras de seguridad y tope de tamaño para todas las peticiones a la API."""
from bson.errors import InvalidId
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders

# La petición legítima más grande (planteles desde el panel admin) ronda los 50 KB.
MAX_BODY_BYTES = 512 * 1024
TOO_LARGE = "La petición es demasiado grande"

SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


class SecurityMiddleware:
    def __init__(self, app, max_body: int = MAX_BODY_BYTES):
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if scope["path"].startswith("/api/auth"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit() and int(length) > self.max_body:
            response = JSONResponse(status_code=413, content={"detail": TOO_LARGE})
            return await response(scope, receive, send_with_headers)

        read = 0

        async def limited_receive():
            # Sin Content-Length (envío por partes) se cuenta lo que va llegando.
            nonlocal read
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                if read > self.max_body:
                    raise HTTPException(status_code=413, detail=TOO_LARGE)
            return message

        await self.app(scope, limited_receive, send_with_headers)


async def _invalid_id_handler(request: Request, exc: InvalidId) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": "ID inválido"})


def install(app: FastAPI) -> None:
    app.add_exception_handler(InvalidId, _invalid_id_handler)
    app.add_middleware(SecurityMiddleware)
