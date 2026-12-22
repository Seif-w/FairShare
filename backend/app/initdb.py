"""Create tables on a fresh database. (Alembic migrations come before staging.)"""
from .db import engine
from .models import Base

if __name__ == "__main__":
    Base.metadata.create_all(engine)
    print("tables ready")
