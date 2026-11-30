import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, TypeVar

from fastapi import Cookie, FastAPI, Header, HTTPException, Response
from sqlalchemy import Engine

from .case import Case
from .db import create_db_engine
from .fallback import build_parser
from .models import CommandRequest, CommandResult, Manifest, Report, SessionDetail, SessionState, ViewActionRequest
from .parser import SpokenAction
from .service import SessionChanged, SessionNotFound, Sessions

COOKIE_NAME = "scrubview_session"
DEFAULT_CASE_DIRECTORY = Path(__file__).resolve().parents[2] / "web" / "public" / "cases" / "demo-001"
SessionCookie = Annotated[str | None, Cookie(alias=COOKIE_NAME)]
ExpectedSession = Annotated[str | None, Header(alias="X-ScrubView-Session", max_length=128)]
Result = TypeVar("Result")
SESSION_ERRORS = {
    404: {"description": "Start a demo session first."},
    412: {"description": "The cookie belongs to a different session than X-ScrubView-Session."},
}
MUTATION_ERRORS = {**SESSION_ERRORS, 409: {"model": CommandResult}}


def create_app(
    case_directory: Path | None = None,
    *,
    engine: Engine | None = None,
    parse: Callable[[str, Case], SpokenAction] | None = None,
) -> FastAPI:
    directory = case_directory or Path(os.environ.get("SCRUBVIEW_CASE_DIR", DEFAULT_CASE_DIRECTORY))
    manifest = Manifest.model_validate_json((directory / "manifest.json").read_bytes())
    database = engine if engine is not None else create_db_engine()
    sessions = Sessions(Case(manifest), database, parse if parse is not None else build_parser())
    secure_cookie = os.environ.get("SCRUBVIEW_COOKIE_SECURE", "false").lower() in {"1", "true", "yes", "on"}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            if engine is None:
                database.dispose()

    app = FastAPI(title="ScrubView API", version="0.2.0", lifespan=lifespan)

    @app.post("/api/demo-sessions", response_model=SessionState)
    def create_session(response: Response) -> SessionState:
        key, state = sessions.create()
        response.set_cookie(COOKIE_NAME, key, httponly=True, secure=secure_cookie, samesite="lax", path="/api")
        return state

    @app.get("/api/session")
    def current_session(response: Response, session_key: SessionCookie = None) -> SessionDetail:
        response.headers["Cache-Control"] = "private, no-store"
        return _with_session(session_key, sessions.get)

    @app.get("/api/session/report", response_model=Report, responses=SESSION_ERRORS)
    def report(
        response: Response, session_key: SessionCookie = None, expected_session: ExpectedSession = None,
    ) -> Report:
        response.headers["Cache-Control"] = "private, no-store"
        return _with_session(session_key, lambda key: sessions.report(key, expected_session))

    @app.post("/api/session/commands", response_model=CommandResult, responses=MUTATION_ERRORS)
    def command(
        request: CommandRequest, response: Response,
        session_key: SessionCookie = None, expected_session: ExpectedSession = None,
    ) -> CommandResult:
        result = _with_session(session_key, lambda key: sessions.mutate(key, request, expected_session))
        return _mutation_response(response, result)

    @app.post("/api/session/view-actions", response_model=CommandResult, responses=MUTATION_ERRORS)
    def view_action(
        request: ViewActionRequest, response: Response,
        session_key: SessionCookie = None, expected_session: ExpectedSession = None,
    ) -> CommandResult:
        result = _with_session(session_key, lambda key: sessions.mutate(key, request, expected_session))
        return _mutation_response(response, result)

    return app


def _with_session(session_key: str | None, callback: Callable[[str], Result]) -> Result:
    if session_key is None:
        raise HTTPException(status_code=404, detail="Start a demo session first.")
    try:
        return callback(session_key)
    except SessionChanged as error:
        raise HTTPException(status_code=412, detail="This browser switched demo sessions. Reload the current view.") from error
    except SessionNotFound as error:
        raise HTTPException(status_code=404, detail="Start a demo session first.") from error


def _mutation_response(response: Response, result: CommandResult) -> CommandResult:
    if result.status == "conflict":
        response.status_code = 409
    return result


app = create_app()
