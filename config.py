import os
from dataclasses import dataclass
from urllib.parse import quote_plus


@dataclass
class DBConfig:
    host: str = os.getenv("MYSQL_HOST", "127.0.0.1")
    port: int = int(os.getenv("MYSQL_PORT", "3306"))
    user: str = os.getenv("MYSQL_USER", "root")
    password: str = os.getenv("MYSQL_PASSWORD", "123456")
    database: str = os.getenv("MYSQL_DATABASE", "quant_analysis")
    charset: str = os.getenv("MYSQL_CHARSET", "utf8mb4")

    @property
    def sqlalchemy_uri(self) -> str:
        pwd = quote_plus(self.password)
        return (
            f"mysql+pymysql://{self.user}:{pwd}"
            f"@{self.host}:{self.port}/{self.database}?charset={self.charset}"
        )

    @property
    def sqlalchemy_server_uri(self) -> str:
        pwd = quote_plus(self.password)
        return (
            f"mysql+pymysql://{self.user}:{pwd}"
            f"@{self.host}:{self.port}/?charset={self.charset}"
        )
