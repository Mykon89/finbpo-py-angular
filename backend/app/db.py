from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# online (banco longe): sem o "SELECT 1" antes de cada requisição; a conexão é renovada antes de o Neon dormir (5 min)
engine = create_engine(settings.database_url, pool_pre_ping=settings.db_pre_ping, pool_recycle=240)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db
