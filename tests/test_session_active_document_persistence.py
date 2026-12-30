"""Issue #4 — Backend persistence of each chat's active_document_id."""

import os
import tempfile
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import routes.document_routes as droutes
import routes.session_routes as sroutes
from core.database import Document
from core.database import Session as DbSession
from core.models import Session as ChatSession
from routes.document_helpers import DocumentPatch
from src.request_models import SessionResponse


@pytest.fixture()
def isolated_db(monkeypatch):
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    engine = create_engine(
        f"sqlite:///{tmp.name}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(sroutes, "SessionLocal", factory)
    monkeypatch.setattr(droutes, "SessionLocal", factory)
    monkeypatch.setattr(sroutes, "_verify_session_owner", lambda *a, **k: None)
    try:
        yield engine, factory
    finally:
        engine.dispose()
        try:
            os.unlink(tmp.name)
        except FileNotFoundError:
            pass


def _req(user="tester"):
    return SimpleNamespace(
        state=SimpleNamespace(current_user=user),
        app=SimpleNamespace(state=SimpleNamespace(auth_manager=None)),
    )


def _session_endpoint(method, path, session_manager):
    router = sroutes.setup_session_routes(session_manager, {}, MagicMock())
    full_path = path if path.startswith("/api") else f"/api{path}"
    for r in router.routes:
        if getattr(r, "path", None) == full_path and method in getattr(r, "methods", set()):
            return r.endpoint
    raise RuntimeError(f"{method} {full_path} not found")


def _doc_endpoint(method, path):
    router = droutes.setup_document_routes(MagicMock(), None)
    for r in router.routes:
        if getattr(r, "path", None) == path and method in getattr(r, "methods", set()):
            return r.endpoint
    raise RuntimeError(f"{method} {path} not found")


def _patch_active_doc(patch_session, sid, active_document_id, user="tester"):
    return patch_session(
        _req(user),
        sid=sid,
        name=None,
        folder=None,
        model=None,
        endpoint_url=None,
        endpoint_id=None,
        cwd=None,
        active_document_id=active_document_id,
    )


def _make_session_mgr(session_objs):
    mgr = MagicMock()
    by_id = {s.id: s for s in session_objs}
    mgr.sessions = by_id
    mgr.get_session.side_effect = lambda sid: by_id[sid]
    mgr.get_sessions_for_user.return_value = by_id
    return mgr


def _seed(factory, owner="tester"):
    sid = "s-" + uuid.uuid4().hex[:8]
    other_sid = "s-" + uuid.uuid4().hex[:8]
    doc1_id = "d-" + uuid.uuid4().hex[:8]
    doc2_id = "d-" + uuid.uuid4().hex[:8]
    other_doc_id = "d-" + uuid.uuid4().hex[:8]
    db = factory()
    try:
        db.add(DbSession(id=sid, owner=owner, name="Chat 1", model="m", endpoint_url="http://x"))
        db.add(DbSession(id=other_sid, owner=owner, name="Chat 2", model="m", endpoint_url="http://x"))
        db.add(Document(
            id=doc1_id, session_id=sid, title="Doc 1", language="markdown",
            current_content="one", version_count=1, is_active=True, owner=owner,
        ))
        db.add(Document(
            id=doc2_id, session_id=sid, title="Doc 2", language="markdown",
            current_content="two", version_count=1, is_active=True, owner=owner,
        ))
        db.add(Document(
            id=other_doc_id, session_id=other_sid, title="Other", language="markdown",
            current_content="other", version_count=1, is_active=True, owner=owner,
        ))
        db.commit()
    finally:
        db.close()
    s1 = ChatSession(id=sid, name="Chat 1", model="m", endpoint_url="http://x", owner=owner)
    s2 = ChatSession(id=other_sid, name="Chat 2", model="m", endpoint_url="http://x", owner=owner)
    return sid, other_sid, doc1_id, doc2_id, other_doc_id, s1, s2


def test_session_schema_and_response_support_nullable_active_document_id():
    cols = {c.name: c for c in DbSession.__table__.columns}
    assert "active_document_id" in cols
    assert cols["active_document_id"].nullable is True

    resp = SessionResponse(id="s1", name="Chat", model="m")
    assert resp.active_document_id is None
    resp_with_doc = SessionResponse(id="s1", name="Chat", model="m", active_document_id="d1")
    assert resp_with_doc.active_document_id == "d1"


def test_migration_adds_active_document_id_column(monkeypatch):
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    engine = create_engine(
        f"sqlite:///{tmp.name}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE sessions (id VARCHAR PRIMARY KEY)"))
    monkeypatch.setattr(cdb, "engine", engine)

    try:
        cdb._migrate_add_session_generation_settings_columns()
        cols = {c["name"] for c in inspect(engine).get_columns("sessions")}
        assert "active_document_id" in cols

        # Idempotent on second run
        cdb._migrate_add_session_generation_settings_columns()
    finally:
        engine.dispose()
        try:
            os.unlink(tmp.name)
        except FileNotFoundError:
            pass


def test_create_session_returns_nullable_active_document_id(isolated_db, monkeypatch):
    mgr = MagicMock()
    mgr.create_session.side_effect = lambda **kw: ChatSession(
        id=kw["session_id"],
        name=kw["name"],
        model=kw["model"],
        endpoint_url=kw["endpoint_url"],
        owner=kw["owner"],
    )
    monkeypatch.setattr("src.event_bus.fire_event", lambda *a, **k: None)
    create_session = _session_endpoint("POST", "/session", mgr)

    resp = create_session(
        _req(),
        name="New Chat",
        endpoint_url="",
        model="m",
        rag=None,
        skip_validation="true",
        api_key="",
        endpoint_id="",
        cwd=None,
        note_id="",
        note_focus_task="",
        incognito=None,
    )
    assert isinstance(resp, SessionResponse)
    assert resp.active_document_id is None


def test_patch_session_persists_and_list_sessions_returns_active_document_id(isolated_db):
    _, factory = isolated_db
    sid, _, doc1_id, doc2_id, _, s1, s2 = _seed(factory)
    mgr = _make_session_mgr([s1, s2])
    patch_session = _session_endpoint("PATCH", "/session/{sid}", mgr)
    list_sessions = _session_endpoint("GET", "/sessions", mgr)

    res = _patch_active_doc(patch_session, sid, doc1_id)
    assert res["active_document_id"] == doc1_id
    assert s1.active_document_id == doc1_id

    sessions = list_sessions(_req())
    by_id = {s["id"]: s for s in sessions}
    assert by_id[sid]["active_document_id"] == doc1_id
    assert by_id[s2.id]["active_document_id"] is None

    # Switch to doc2
    res2 = _patch_active_doc(patch_session, sid, doc2_id)
    assert res2["active_document_id"] == doc2_id

    # Clear with empty string
    res3 = _patch_active_doc(patch_session, sid, "")
    assert res3["active_document_id"] is None
    assert s1.active_document_id is None


def test_patch_session_rejects_foreign_missing_or_deleted_document(isolated_db):
    _, factory = isolated_db
    sid, _, doc1_id, _, other_doc_id, s1, s2 = _seed(factory)
    mgr = _make_session_mgr([s1, s2])
    patch_session = _session_endpoint("PATCH", "/session/{sid}", mgr)

    # Belongs to another session
    with pytest.raises(HTTPException) as exc:
        _patch_active_doc(patch_session, sid, other_doc_id)
    assert exc.value.status_code == 404

    # Does not exist
    with pytest.raises(HTTPException) as exc:
        _patch_active_doc(patch_session, sid, "nonexistent-doc")
    assert exc.value.status_code == 404

    # Soft-deleted
    db = factory()
    try:
        db.query(Document).filter(Document.id == doc1_id).update({"is_active": False})
        db.commit()
    finally:
        db.close()
    with pytest.raises(HTTPException) as exc:
        _patch_active_doc(patch_session, sid, doc1_id)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_delete_document_clears_session_active_document_id(isolated_db):
    _, factory = isolated_db
    sid, _, doc1_id, _, _, s1, s2 = _seed(factory)
    mgr = _make_session_mgr([s1, s2])
    patch_session = _session_endpoint("PATCH", "/session/{sid}", mgr)
    delete_document = _doc_endpoint("DELETE", "/api/document/{doc_id}")

    _patch_active_doc(patch_session, sid, doc1_id)
    await delete_document(_req(), doc1_id)

    db = factory()
    try:
        row = db.query(DbSession).filter(DbSession.id == sid).first()
        assert row.active_document_id is None
    finally:
        db.close()


@pytest.mark.asyncio
async def test_move_or_detach_document_clears_old_session_active_document_id(isolated_db):
    _, factory = isolated_db
    sid, other_sid, doc1_id, doc2_id, _, s1, s2 = _seed(factory)
    mgr = _make_session_mgr([s1, s2])
    patch_session = _session_endpoint("PATCH", "/session/{sid}", mgr)
    patch_document = _doc_endpoint("PATCH", "/api/document/{doc_id}")

    # Move active doc to another session -> clears old session
    _patch_active_doc(patch_session, sid, doc1_id)
    await patch_document(_req(), doc1_id, DocumentPatch(session_id=other_sid))
    db = factory()
    try:
        row = db.query(DbSession).filter(DbSession.id == sid).first()
        assert row.active_document_id is None
    finally:
        db.close()

    # Detach active doc -> clears session; unlinking a different doc leaves pointer
    _patch_active_doc(patch_session, sid, doc2_id)
    await patch_document(_req(), doc1_id, DocumentPatch(session_id=""))
    db = factory()
    try:
        row = db.query(DbSession).filter(DbSession.id == sid).first()
        assert row.active_document_id == doc2_id
    finally:
        db.close()

    await patch_document(_req(), doc2_id, DocumentPatch(session_id=""))
    db = factory()
    try:
        row = db.query(DbSession).filter(DbSession.id == sid).first()
        assert row.active_document_id is None
    finally:
        db.close()
