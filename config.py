import os
from dataclasses import dataclass
from urllib.parse import quote_plus


@dataclass
class DBConfig:
    """数据库连接配置。

    优先读取环境变量；未配置时使用本地默认值。
    """

    host: str = os.getenv("MYSQL_HOST", "127.0.0.1")
    port: int = int(os.getenv("MYSQL_PORT", "3306"))
    user: str = os.getenv("MYSQL_USER", "root")
    password: str = os.getenv("MYSQL_PASSWORD", "123456")
    database: str = os.getenv("MYSQL_DATABASE", "quant_analysis")
    charset: str = os.getenv("MYSQL_CHARSET", "utf8mb4")

    @property
    def sqlalchemy_uri(self) -> str:
        """返回包含具体数据库名的 SQLAlchemy 连接串。"""
        pwd = quote_plus(self.password)
        return (
            f"mysql+pymysql://{self.user}:{pwd}"
            f"@{self.host}:{self.port}/{self.database}?charset={self.charset}"
        )

    @property
    def sqlalchemy_server_uri(self) -> str:
        """返回仅连接 MySQL 服务端的连接串（不指定数据库）。"""
        pwd = quote_plus(self.password)
        return (
            f"mysql+pymysql://{self.user}:{pwd}"
            f"@{self.host}:{self.port}/?charset={self.charset}"
        )
