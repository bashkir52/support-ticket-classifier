import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError

from app.admin import router as admin_router
from app.auth.api import router as auth_router
from app.classifier import MODEL_PATH, Classifier
from app.db.session import open_engine, session_cookie_secure
from app.tickets import router as tickets_router


logger = logging.getLogger(__name__)
STATIC_PATH = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    with open_engine() as engine:
        app.state.engine = engine
        try:
            app.state.classifier = Classifier(MODEL_PATH)
        except Exception:
            logger.exception("Не удалось загрузить модель классификации")
            app.state.classifier = None
        yield


def create_app() -> FastAPI:
    app = FastAPI(title="Классификация обращений в техподдержку", lifespan=lifespan)
    app.state.secure_cookie = session_cookie_secure()
    for router in (auth_router, tickets_router, admin_router):
        app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_PATH), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_PATH / "index.html")

    @app.middleware("http")
    async def response_headers(request, call_next):
        response = await call_next(request)
        if response.headers.get("content-type") == "application/json":
            response.headers["content-type"] = "application/json; charset=utf-8"
        if request.url.path.startswith("/api/auth/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, error):
        # В ошибку не должны попадать значения полей, например пароль.
        detail = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(OperationalError)
    async def database_unavailable(_request, error):
        logger.error("База данных временно недоступна (%s)", type(error.orig).__name__)
        return JSONResponse(status_code=503, content={"detail": "База данных временно недоступна"})

    return app


app = create_app()
