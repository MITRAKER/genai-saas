import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# The service refuses to start without a JWT secret before test collection.
os.environ.setdefault("JWT_SECRET", "test-only-" + "x" * 32)

from app import main
from app.db import Base, get_db

# In-memory SQLite keeps unit tests fast; CI also runs against real Postgres.
engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(bind=engine)


@pytest.fixture
def core_engine():
    return engine


@pytest.fixture
def core_sessions():
    return TestingSession


@pytest.fixture
def client(monkeypatch):
    Base.metadata.drop_all(engine)
    monkeypatch.setattr(main, "engine", engine)

    def override():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    main.app.dependency_overrides[get_db] = override
    with TestClient(main.app) as test_client:
        yield test_client
    main.app.dependency_overrides.clear()
