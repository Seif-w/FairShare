import logging
from pathlib import Path
import time
import uuid
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from .friendly import human_validation
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from .api import router
from .config import get_settings
from .db import engine

log = logging.getLogger("fairshare")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def create_app() -> FastAPI:
    get_settings()  # fail fast on bad config
    app = FastAPI(title="FairShare API", version="1.0.0", openapi_url="/api/v1/openapi.json")

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        rid, t0 = uuid.uuid4().hex[:8], time.time()
        try:
            resp = await call_next(request)
        except Exception:
            log.exception("rid=%s %s %s crashed", rid, request.method, request.url.path)
            raise
        resp.headers["X-Request-Id"] = rid
        log.info("rid=%s %s %s -> %s %.0fms", rid, request.method, request.url.path, resp.status_code,
                 (time.time() - t0) * 1000)
        return resp

    @app.exception_handler(RequestValidationError)
    async def friendly_422(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": human_validation(exc.errors())}, status_code=422)

    @app.get("/health")
    def health():  # a new deploy takes traffic only after this passes
        with engine.connect() as c:
            c.execute(text("select 1"))
        return {"status": "ok"}

    app.include_router(router)
    app.mount('/', StaticFiles(directory=Path(__file__).parent.parent / 'static', html=True), name='web')  # the website
    return app


app = create_app()
