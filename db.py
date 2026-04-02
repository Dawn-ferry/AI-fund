from __future__ import annotations

from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from config import DBConfig


class Database:
    """项目数据库访问封装。

    仅提供三类能力：
    1) 执行 SQL 文件（用于初始化）
    2) 执行写操作 SQL
    3) 查询并返回 DataFrame
    """

    def __init__(self, config: DBConfig | None = None):
        """创建数据库引擎与连接池。"""
        self.config = config or DBConfig()
        # 常驻连接池，避免频繁建连开销。
        self.engine: Engine = create_engine(
            self.config.sqlalchemy_uri,
            pool_recycle=3600,
            pool_pre_ping=True,
            future=True,
        )

    def ensure_database_exists(self) -> None:
        """确保目标数据库存在。"""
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
        """按分号切分并执行 SQL 文件中的语句。"""
        self.ensure_database_exists()
        sql_path = Path(sql_file)
        content = sql_path.read_text(encoding="utf-8-sig")
        chunks = [c.strip() for c in content.split(";") if c.strip()]
        with self.engine.begin() as conn:
            for statement in chunks:
                stmt = statement.lstrip().lower()
                # 这些语句在运行时由代码统一处理，不重复执行。
                if stmt.startswith("create database") or stmt.startswith("use "):
                    continue
                conn.execute(text(statement))

    def execute(self, sql: str, params: dict | None = None) -> None:
        """执行写操作/DDL 语句。"""
        with self.engine.begin() as conn:
            conn.execute(text(sql), params or {})

    def query_df(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        """执行查询并返回 pandas DataFrame。"""
        with self.engine.begin() as conn:
            return pd.read_sql(text(sql), conn, params=params)
