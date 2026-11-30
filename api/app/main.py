import os
from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager
from functools import cache
from pathlib import Path
from typing import Annotated, TypeVar

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from sqlalchemy import Engine

from .case import Case
from .db import create_db_engine
from .fallback import build_parser
from .models import CommandRequest, CommandResult, Manifest, Report, SessionDetail, SessionState, ViewActionRequest
from .parser import SpokenAction
from .service import SessionChanged, SessionNotFound, Sessions

COOKIE_NAME = "scrubview_session"
DEFAULT_CASE = "kidney"
LEGACY_CASE = "demo-001"
CASE_IDS = frozenset({DEFAULT_CASE, "liver", "chest", LEGACY_CASE})
DEFAULT_CASE_ROOT = Path(__file__).resolve().parents[2] / "web" / "public" / "cases"
CASE_HEADER = "X-ScrubView-Case"
RequestedCase = Annotated[
    str | None, Header(alias=CASE_HEADER, description="Case slug; defaults to kidney or the configured single case."),
]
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
    case_root: Path | None = None,
    engine: Engine | None = None,
    parse: Callable[[str, Case], SpokenAction] | None = None,
) -> FastAPI:
    if case_root is not None and case_directory is not None:
        raise ValueError("Pass either case_root or case_directory, not both.")
    if case_root is None and case_directory is None and (override := os.environ.get("SCRUBVIEW_CASE_DIR")):
        case_directory = Path(override)
    root = case_root or Path(os.environ.get("SCRUBVIEW_CASES_DIR") or DEFAULT_CASE_ROOT)
    directories = {slug: root / slug for slug in CASE_IDS}
    database = engine if engine is not None else create_db_engine()
    resources = ExitStack()
    if engine is None:
        resources.callback(database.dispose)
    parser = parse if parse is not None else build_parser(resources)
    secure_cookie = os.environ.get("SCRUBVIEW_COOKIE_SECURE", "false").lower() in {"1", "true", "yes", "on"}

    def read_sessions(directory: Path) -> Sessions:
        manifest = Manifest.model_validate_json((directory / "manifest.json").read_bytes())
        return Sessions(Case(manifest), database, parser)

    single = read_sessions(case_directory) if case_directory is not None else None
    selectable = CASE_IDS if single is None else CASE_IDS & {single.case.manifest.case_id}

    @cache
    def registered_sessions(slug: str) -> Sessions:
        # Don't require every fixture to be mounted just to import the registry.
        sessions = read_sessions(directories[slug])
        if sessions.case.manifest.case_id != slug:
            raise ValueError(f"The manifest for {slug!r} must declare that case_id.")
        return sessions

    def selected_sessions(request: Request, case_id: RequestedCase = None) -> Sessions:
        if case_id is not None and (case_id not in selectable or len(request.headers.getlist(CASE_HEADER)) != 1):
            raise HTTPException(status_code=400, detail=f"Unknown or ambiguous {CASE_HEADER}.")
        if single is not None:
            return single
        return registered_sessions(DEFAULT_CASE if case_id is None else case_id)

    SelectedSessions = Annotated[Sessions, Depends(selected_sessions)]

    def cookie_name(sessions: Sessions) -> str:
        slug = sessions.case.manifest.case_id
        # Keep the released phantom's only browser credential valid after upgrade.
        return COOKIE_NAME if single is not None or slug == LEGACY_CASE else f"{COOKIE_NAME}_{slug}"

    def session_cookie(request: Request, sessions: SelectedSessions) -> str | None:
        return request.cookies.get(cookie_name(sessions))

    SessionCookie = Annotated[str | None, Depends(session_cookie)]

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        with resources:
            yield

    app = FastAPI(title="ScrubView API", version="0.2.0", lifespan=lifespan,
                  responses={400: {"description": f"Unknown or ambiguous {CASE_HEADER}."}})

    @app.post("/api/demo-sessions", response_model=SessionState)
    def create_session(response: Response, sessions: SelectedSessions) -> SessionState:
        key, state = sessions.create()
        response.set_cookie(cookie_name(sessions), key, httponly=True, secure=secure_cookie, samesite="lax", path="/api")
        return state

    @app.get("/api/session")
    def current_session(response: Response, sessions: SelectedSessions, session_key: SessionCookie) -> SessionDetail:
        response.headers["Cache-Control"] = "private, no-store"
        return _with_session(session_key, sessions.get)

    @app.get("/api/session/report", response_model=Report, responses=SESSION_ERRORS)
    def report(
        response: Response, sessions: SelectedSessions, session_key: SessionCookie,
        expected_session: ExpectedSession = None,
    ) -> Report:
        response.headers["Cache-Control"] = "private, no-store"
        return _with_session(session_key, lambda key: sessions.report(key, expected_session))

    @app.post("/api/session/commands", response_model=CommandResult, responses=MUTATION_ERRORS)
    def command(
        request: CommandRequest, response: Response, sessions: SelectedSessions,
        session_key: SessionCookie, expected_session: ExpectedSession = None,
    ) -> CommandResult:
        result = _with_session(session_key, lambda key: sessions.mutate(key, request, expected_session))
        return _mutation_response(response, result)

    @app.post("/api/session/view-actions", response_model=CommandResult, responses=MUTATION_ERRORS)
    def view_action(
        request: ViewActionRequest, response: Response, sessions: SelectedSessions,
        session_key: SessionCookie, expected_session: ExpectedSession = None,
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
