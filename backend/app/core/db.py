from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


class Database:
    def __init__(self, url: str) -> None:
        if url.startswith("sqlite"):
            self.engine = create_engine(url, connect_args={"check_same_thread": False})
            event.listen(self.engine, "connect", self._enable_sqlite_foreign_keys)
        else:
            self.engine = create_engine(
                url, pool_pre_ping=True, pool_recycle=1800, pool_size=8,
                max_overflow=8, pool_timeout=10, connect_args={"connect_timeout": 5},
            )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _enable_sqlite_foreign_keys(dbapi_connection, _) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
