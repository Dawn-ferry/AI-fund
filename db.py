from __future__ import annotations

from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from config import DBConfig


class Database:
    def __init__(self, config: DBConfig | None = None):
        self.config = config or DBConfig()
        self.engine: Engine = create_engine(
            self.config.sqlalchemy_uri,
            pool_recycle=3600,
            pool_pre_ping=True,
            future=True,
        )

    def ensure_database_exists(self) -> None:
        sql = (
            f"CREATE DATABASE IF NOT EXISTS `{self.config.database}` "
            f"DEFAULT CHARACTER SET {self.config.charset}"
        )
        server_engine = create_engine(
            self.config.sqlalchemy_server_uri,
            pool_recycle=3600,
            pool_pre_ping=True,
            future=True,
        )
        with server_engine.begin() as conn:
            conn.execute(text(sql))

    def execute_sql_file(self, sql_file: str | Path) -> None:
        self.ensure_database_exists()
        sql_path = Path(sql_file)
        content = sql_path.read_text(encoding="utf-8-sig")
        chunks = [c.strip() for c in content.split(";") if c.strip()]
        with self.engine.begin() as conn:
            for statement in chunks:
                stmt = statement.lstrip().lower()
                if stmt.startswith("create database") or stmt.startswith("use "):
                    continue
                conn.execute(text(statement))

    def execute(self, sql: str, params: dict | None = None) -> None:
        with self.engine.begin() as conn:
            conn.execute(text(sql), params or {})

    def query_df(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        with self.engine.begin() as conn:
            return pd.read_sql(text(sql), conn, params=params)
