"""FastAPI application entry point for the cumplo-accountant service."""

from logging import CRITICAL, DEBUG, INFO, basicConfig, getLogger

import google.cloud.logging
from cumplo_common.dependencies import authenticate
from cumplo_common.middlewares import PubSubMiddleware
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from cumplo_accountant import routers
from cumplo_accountant.utils.constants import IS_TESTING, LOG_FORMAT

# NOTE: Mute noisy third-party loggers. The addresses that httpx logs contain personal data
for module in ("google", "httpcore", "httpx", "urllib3"):
    getLogger(module).setLevel(CRITICAL)

getLogger("cumplo_common").setLevel(DEBUG)

if IS_TESTING:
    basicConfig(level=INFO, format=LOG_FORMAT)
else:
    client = google.cloud.logging.Client()
    client.setup_logging(log_level=DEBUG)


app = FastAPI(dependencies=[Depends(authenticate)])
app.add_middleware(PubSubMiddleware)

app.include_router(routers.credentials.router)
app.include_router(routers.portfolio.router)
app.include_router(routers.permission.router)
app.include_router(routers.investments.router)
app.include_router(routers.analytics.router)
app.include_router(routers.private.router)


@app.exception_handler(RequestValidationError)
def handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
    """Name the wrong fields without repeating their values, which may include a password."""
    fields = [{"field": ".".join(map(str, x["loc"])), "problem": x["msg"]} for x in error.errors()]
    return JSONResponse({"detail": fields}, status_code=422)
