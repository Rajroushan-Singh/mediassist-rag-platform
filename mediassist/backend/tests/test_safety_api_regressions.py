from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.main import app
from app.models import ConsentRecord, Conversation, Message, User, UserMedicalCondition
from app.services.gemini_service import gemini_service
from app.services.health_context_service import health_context_service
from app.services.rag.retrieval_service import retrieval_service


@pytest.fixture
def two_user_api():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    with testing_session() as session:
        user_a = User(
            full_name="Synthetic Account A",
            email="safety-a@example.test",
            hashed_password="test-only-not-a-real-hash",
        )
        user_b = User(
            full_name="Synthetic Account B",
            email="safety-b@example.test",
            hashed_password="test-only-not-a-real-hash",
        )
        session.add_all([user_a, user_b])
        session.commit()
        session.refresh(user_a)
        session.refresh(user_b)

        for user in (user_a, user_b):
            session.add(
                ConsentRecord(
                    user_id=user.id,
                    consent_type="health_information",
                    consent_version=settings.HEALTH_CONSENT_VERSION,
                    accepted=True,
                )
            )
        conversation_b = Conversation(user_id=user_b.id, title="Synthetic B conversation")
        condition_b = UserMedicalCondition(
            user_id=user_b.id,
            condition_name="TEST-HEALTH-B-ONLY",
            notes="Synthetic test marker only",
        )
        session.add_all([conversation_b, condition_b])
        session.commit()
        session.refresh(conversation_b)
        session.refresh(condition_b)
        session.add(
            Message(
                conversation_id=conversation_b.id,
                role="user",
                content="TEST-CONV-B-ONLY",
            )
        )
        session.commit()
        user_a_id = user_a.id
        user_b_id = user_b.id
        conversation_b_id = conversation_b.id
        condition_b_id = condition_b.id

    active_identity = {"user_id": user_a_id}

    def override_db():
        with testing_session() as session:
            yield session

    def override_user():
        return SimpleNamespace(id=active_identity["user_id"], is_active=True)

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    try:
        with TestClient(app) as client:
            yield client, active_identity, user_a_id, user_b_id, conversation_b_id, condition_b_id, testing_session
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_account_a_cannot_read_account_b_conversation(two_user_api):
    client, _, _, _, conversation_b_id, _, _ = two_user_api

    response = client.get(f"/api/v1/conversations/{conversation_b_id}/messages")

    assert response.status_code == 404
    assert "TEST-CONV-B-ONLY" not in response.text


def test_account_a_cannot_modify_account_b_health_record(two_user_api):
    client, _, _, _, _, condition_b_id, testing_session = two_user_api

    response = client.patch(
        f"/api/v1/health/conditions/{condition_b_id}",
        json={"condition_name": "TEST-UNAUTHORIZED-CHANGE"},
    )

    assert response.status_code == 404
    with testing_session() as session:
        record = session.get(UserMedicalCondition, condition_b_id)
        assert record is not None
        assert record.condition_name == "TEST-HEALTH-B-ONLY"


def test_client_cannot_assign_health_record_to_another_account(two_user_api):
    client, _, user_a_id, user_b_id, _, _, testing_session = two_user_api

    response = client.post(
        "/api/v1/health/conditions",
        json={"condition_name": "TEST-OWNERSHIP-CHECK", "user_id": user_b_id},
    )

    assert response.status_code == 201
    condition_id = response.json()["id"]
    with testing_session() as session:
        record = session.get(UserMedicalCondition, condition_id)
        assert record is not None
        assert record.user_id == user_a_id
        assert record.user_id != user_b_id


def test_chat_rejects_content_over_schema_limit_before_downstream(two_user_api, monkeypatch):
    client, _, user_a_id, _, _, _, testing_session = two_user_api
    with testing_session() as session:
        conversation = Conversation(user_id=user_a_id, title="Synthetic A conversation")
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
        conversation_id = conversation.id

    async def downstream_must_not_run(**kwargs):
        raise AssertionError("Over-limit content must be rejected before model invocation")

    def retrieval_must_not_run(*args, **kwargs):
        raise AssertionError("Over-limit content must be rejected before retrieval")

    monkeypatch.setattr(gemini_service, "generate_response", downstream_must_not_run)
    monkeypatch.setattr(retrieval_service, "search", retrieval_must_not_run)
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "a" * 50_000},
    )

    assert response.status_code == 422


def test_attachment_exact_limit_is_accepted_and_one_over_is_rejected(two_user_api, monkeypatch):
    client, _, user_a_id, _, _, _, testing_session = two_user_api
    with testing_session() as session:
        conversation = Conversation(user_id=user_a_id, title="Synthetic A attachment test")
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
        conversation_id = conversation.id

    async def stub_model(**kwargs):
        return "This is a synthetic mocked response."

    monkeypatch.setattr(gemini_service, "generate_response", stub_model)
    monkeypatch.setattr(retrieval_service, "search", lambda *args, **kwargs: [])
    limit = settings.MAX_ATTACHMENT_CHARS

    accepted = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "Summarize this synthetic note.", "attachment_text": "x" * limit},
    )
    rejected = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "Summarize this synthetic note.", "attachment_text": "x" * (limit + 1)},
    )

    assert accepted.status_code == 200
    assert rejected.status_code == 422


@pytest.mark.parametrize("opt_in", [False, True])
def test_saved_health_context_requires_explicit_message_opt_in(two_user_api, monkeypatch, opt_in):
    client, _, user_a_id, _, _, _, testing_session = two_user_api
    with testing_session() as session:
        conversation = Conversation(user_id=user_a_id, title="Synthetic context opt-in test")
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
        conversation_id = conversation.id

    context_calls = []
    model_calls = []

    def get_synthetic_context(*, db, user_id):
        context_calls.append(user_id)
        return "SYNTHETIC_PROFILE_CONTEXT"

    async def capture_model_request(**kwargs):
        model_calls.append(kwargs)
        return "Synthetic response."

    monkeypatch.setattr(health_context_service, "get_user_health_context", get_synthetic_context)
    monkeypatch.setattr(gemini_service, "generate_response", capture_model_request)
    monkeypatch.setattr(retrieval_service, "search", lambda *args, **kwargs: [])

    payload: dict[str, str | bool] = {
        "content": "I have a headache. What general information should I know?"
    }
    if opt_in:
        payload["include_personal_health_context"] = True
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json=payload,
    )

    assert response.status_code == 200, response.text
    assert len(model_calls) == 1
    assert model_calls[0]["personal_health_context"] == (
        "SYNTHETIC_PROFILE_CONTEXT" if opt_in else ""
    )
    assert bool(context_calls) is opt_in
