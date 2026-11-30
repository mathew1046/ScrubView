import json
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from .case import Case
from .db import CaseEvent, DemoSession, SavedReference
from .models import (
    CommandRequest, CommandResult, ManualAction, OpenReference, Report, ReportEntry,
    SessionDetail, SessionState, View, ViewActionRequest,
)
from .parser import Capture, OpenNumber, SpokenAction, Unsupported
from .reducer import EvidencePayload, reduce_view


class SessionNotFound(LookupError):
    pass


class SessionChanged(LookupError):
    pass


Mutation = CommandRequest | ViewActionRequest
# A capture binds to the revision *before* its event advances the session. These
# revisions order captures even when clocks differ across API workers.
_REPORT_ORDER = (SavedReference.captured_revision, SavedReference.id)


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _request_identity(request: Mutation) -> tuple[dict, str]:
    endpoint = "/api/session/commands" if isinstance(request, CommandRequest) else "/api/session/view-actions"
    payload = {"endpoint": endpoint, **request.model_dump(mode="json")}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return payload, _digest(canonical)


class Sessions:
    def __init__(self, case: Case, engine: Engine, parse: Callable[[str, Case], SpokenAction]):
        self.case = case
        self._db = sessionmaker(engine)
        self._parse = parse

    def create(self) -> tuple[str, SessionState]:
        token = token_urlsafe(32)
        session_id = uuid4()
        state = SessionState(session_id=str(session_id), revision=0, view=self.case.initial_view())
        with self._db.begin() as db:
            db.add(DemoSession(
                id=session_id, token_hash=_digest(token), case_id=state.view.case_id,
                revision=state.revision, view=state.view.model_dump(mode="json"),
            ))
        return token, state

    def get(self, key: str) -> SessionDetail:
        with self._db.begin() as db:
            # A shared lock keeps the revision and the report at the same point in time.
            row = self._session(db, _digest(key), write=False)
            view = View.model_validate(row.view)
            return SessionDetail(
                session_id=str(row.id), revision=row.revision, view=view, asset_revision=view.asset_revision,
                report=self._report(db, row.id),
            )

    def report(self, key: str, expected_session_id: str | None = None) -> Report:
        with self._db.begin() as db:
            row = self._session(db, _digest(key), write=False, expected_session_id=expected_session_id)
            return self._report(db, row.id)

    def _session(self, db: Session, token_hash: str, *, write: bool, expected_session_id: str | None = None) -> DemoSession:
        case_id = self.case.manifest.case_id
        row = db.scalar(
            select(DemoSession).where(DemoSession.token_hash == token_hash, DemoSession.case_id == case_id)
            .with_for_update(read=not write)
        )
        # Check ownership independently of the cookie name before returning a
        # report, replaying an event, or parsing a command.
        if row is None or row.view.get("case_id") != case_id:
            raise SessionNotFound
        if expected_session_id is not None and expected_session_id != str(row.id):
            raise SessionChanged
        return row

    @staticmethod
    def _report(db: Session, session_id: UUID) -> Report:
        entries = db.execute(
            select(SavedReference.id, SavedReference.note, SavedReference.created_at)
            .where(SavedReference.session_id == session_id)
            .order_by(*_REPORT_ORDER)
        )
        return Report(entries=[
            ReportEntry(evidence_id=str(evidence_id), note=note, created_at=created_at)
            for evidence_id, note, created_at in entries
        ])

    def mutate(self, key: str, request: Mutation, expected_session_id: str | None = None) -> CommandResult:
        token_hash = _digest(key)
        payload, request_hash = _request_identity(request)
        if isinstance(request, CommandRequest):
            with self._db.begin() as db:
                row = self._session(db, token_hash, write=True, expected_session_id=expected_session_id)
                result = self._precheck(db, row, request, payload, request_hash)
                if result is not None:
                    return result

            # The parser may call a remote model. Release both transaction and
            # connection first; another worker is free to advance the session.
            action = self._parse(request.transcript, self.case)
        else:
            action = request.action

        with self._db.begin() as db:
            row = self._session(db, token_hash, write=True, expected_session_id=expected_session_id)
            result = self._precheck(db, row, request, payload, request_hash, action)
            if result is not None:
                return result
            if isinstance(action, Capture) and request.rendered_revision != row.revision:
                return self._conflict(row, "Wait for both panels to display the current view before saving.")

            view = View.model_validate(row.view)
            reference = self._reference(db, row, action)
            reduction = reduce_view(self.case, view, action, reference[1] if reference is not None else None)
            captured_revision = row.revision
            if reduction.status == "applied":
                row.revision += 1
                row.view = reduction.view.model_dump(mode="json")
            evidence_id = uuid4() if reduction.capture_note is not None else None
            result = CommandResult(
                session_id=str(row.id), revision=row.revision, view=reduction.view,
                status=reduction.status, message=reduction.message,
                evidence_id=str(evidence_id) if evidence_id is not None else None,
                restored_evidence_id=str(reference[0]) if reference is not None and reduction.status == "applied" else None,
            )
            event_id = self._record(db, row, payload, request_hash, action.model_dump(mode="json"), result)
            if evidence_id is not None:
                # Insert the owning event before its FK is referenced, in the same transaction.
                db.flush()
                snapshot = EvidencePayload(
                    view=view, frame_of_reference_uid=self.case.manifest.frame_of_reference_uid,
                    series_uid=self.case.manifest.series_uid,
                )
                db.add(SavedReference(
                    id=evidence_id, session_id=row.id, event_id=event_id, captured_revision=captured_revision,
                    payload=snapshot.model_dump(mode="json"), note=reduction.capture_note, created_at=datetime.now(UTC),
                ))
            return result

    def _precheck(
        self, db: Session, row: DemoSession, request: Mutation, payload: dict, request_hash: str,
        action: SpokenAction | ManualAction | None = None,
    ) -> CommandResult | None:
        previous = db.scalar(select(CaseEvent).where(
            CaseEvent.session_id == row.id, CaseEvent.command_id == request.command_id,
        ))
        if previous is not None:
            if previous.request_hash == request_hash:
                return CommandResult.model_validate({**previous.outcome, "session_id": str(row.id)})
            return self._conflict(row, "This command ID was used for a different request.")
        if request.expected_revision != row.revision:
            return self._conflict(row, "The view changed. Review the current view and try again.")

        view = View.model_validate(row.view)
        if error := self.case.view_error(view):
            message = f"{error} Start a new demo session."
            result = CommandResult(session_id=str(row.id), revision=row.revision, view=view, status="unsupported", message=message)
            if action is None:
                action = Unsupported(message=message)
            self._record(db, row, payload, request_hash, action.model_dump(mode="json"), result)
            return result
        return None

    @staticmethod
    def _conflict(row: DemoSession, message: str) -> CommandResult:
        return CommandResult(session_id=str(row.id), revision=row.revision, view=row.view, status="conflict", message=message)

    @staticmethod
    def _record(
        db: Session, row: DemoSession, payload: dict, request_hash: str, action: dict, result: CommandResult,
    ) -> UUID:
        event_id = uuid4()
        db.add(CaseEvent(
            id=event_id, session_id=row.id, command_id=payload["command_id"], request_hash=request_hash,
            request=payload, action=action, outcome=result.model_dump(mode="json"), resulting_revision=result.revision,
        ))
        return event_id

    @staticmethod
    def _reference(
        db: Session, row: DemoSession, action: SpokenAction | ManualAction,
    ) -> tuple[UUID, EvidencePayload] | None:
        query = select(SavedReference.id, SavedReference.payload).where(SavedReference.session_id == row.id)
        if isinstance(action, OpenNumber):
            if not 1 <= action.number <= row.revision:
                return None
            query = query.order_by(*_REPORT_ORDER).offset(action.number - 1).limit(1)
        elif isinstance(action, OpenReference):
            try:
                evidence_id = UUID(action.evidence_id)
            except ValueError:
                return None
            query = query.where(SavedReference.id == evidence_id)
        else:
            return None
        saved = db.execute(query).one_or_none()
        return (saved.id, EvidencePayload.model_validate(saved.payload)) if saved is not None else None
