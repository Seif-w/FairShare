import os
import tempfile

os.environ.update(FAIRSHARE_DATABASE_URL="postgresql+psycopg2://fs:fs@localhost/fairshare_test",
                  FAIRSHARE_SECRET_KEY="t" * 40, FAIRSHARE_UPLOAD_DIR=tempfile.mkdtemp())
import pytest
from sqlalchemy import text
from app.db import engine
from app.models import Base


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


@pytest.fixture(autouse=True)
def clean():
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ",".join(Base.metadata.tables) + " RESTART IDENTITY CASCADE"))
