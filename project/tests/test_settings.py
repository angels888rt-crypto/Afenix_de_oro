from sqlalchemy.engine import make_url

from app.infrastructure.config.settings import Settings


def test_database_url_uses_driver_specific_async_url_and_escapes_credentials() -> None:
    settings = Settings(
        _env_file=None,
        db_host="db.example.com",
        db_port=11152,
        db_name="defaultdb",
        db_user="app user",
        db_password="p@ss/word",
    )

    url = make_url(settings.database_url_async)

    assert url.drivername == "mysql+aiomysql"
    assert url.host == "db.example.com"
    assert url.port == 11152
    assert url.username == "app user"
    assert url.password == "p@ss/word"


def test_database_url_override_normalizes_common_mysql_schemes(monkeypatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "mysql://app:secret@db.example.com:11152/defaultdb",
    )
    settings = Settings(_env_file=None)

    url = make_url(settings.database_url_async)

    assert url.drivername == "mysql+aiomysql"
    assert url.host == "db.example.com"
    assert url.port == 11152
    assert url.database == "defaultdb"
