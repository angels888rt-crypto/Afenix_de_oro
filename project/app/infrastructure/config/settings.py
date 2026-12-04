"""Application configuration settings."""
from functools import lru_cache
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    """Application settings from environment variables."""
    
    # Application
    app_name: str = "Restaurant Order Management System"
    app_version: str = "1.0.0"
    app_env: str = "development"
    debug: bool = False
    
    # Database
    db_host: str = "localhost"
    db_port: int = 3306
    db_name: str = "restaurant_db"
    db_user: str = "root"
    db_password: str = ""
    database_url_override: Optional[str] = Field(default=None, validation_alias="DATABASE_URL")
    db_ssl_ca: Optional[str] = None
    db_pool_size: int = 20
    db_max_overflow: int = 10
    
    # JWT
    jwt_secret: str = "your-super-secret-key-change-this-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 30
    jwt_refresh_expire_days: int = 7
    
    # Server
    server_host: str = "0.0.0.0"
    server_port: int = 8000
    reload: bool = False
    
    # CORS
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:8000"]
    
    class Config:
        env_file = ".env"
        case_sensitive = False
    
    @property
    def database_url(self) -> str:
        """Generate database URL."""
        return self._database_url("mysql+pymysql")
    
    @property
    def database_url_async(self) -> str:
        """Generate async database URL."""
        return self._database_url("mysql+aiomysql")

    def _database_url(self, drivername: str) -> str:
        if self.database_url_override and self.database_url_override.strip():
            url = make_url(self.database_url_override.strip())
            if url.drivername not in ("mysql", "mysql+pymysql", "mysql+aiomysql"):
                raise ValueError("DATABASE_URL must use a MySQL connection scheme.")
            return url.set(drivername=drivername).render_as_string(hide_password=False)

        return URL.create(
            drivername=drivername,
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        ).render_as_string(hide_password=False)


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
