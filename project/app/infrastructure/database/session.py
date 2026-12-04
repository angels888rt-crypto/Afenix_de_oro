"""Database session management."""
import ssl
from typing import AsyncGenerator

from app.domain.entities import User
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.exc import OperationalError

from app.infrastructure.config import settings

connect_args = {"connect_timeout": 10}
db_ssl_ca = getattr(settings, "db_ssl_ca", None)
if db_ssl_ca:
    connect_args["ssl"] = ssl.create_default_context(cafile=db_ssl_ca)

# Create async engine
engine = create_async_engine(
    settings.database_url_async,
    echo=settings.debug,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
    connect_args=connect_args,
)

# Session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


def column_exists(columns: list[dict], column_name: str) -> bool:
    """Return True if a column with the given name exists in the inspected schema."""
    return any(column.get("name") == column_name for column in columns)

from app.infrastructure.database.models.database_models import UserModel


def _column_names(sync_connection, table_name: str) -> set[str]:
    return {
        column["name"]
        for column in inspect(sync_connection).get_columns(table_name)
    }


def _add_column_if_missing(sync_connection, table_name: str, column_name: str, ddl: str) -> None:
    """Add a column to an existing table when it is missing."""
    try:
        columns = _column_names(sync_connection, table_name)
    except Exception:
        return
    if column_name in columns:
        return
    try:
        sync_connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {ddl}"))
    except Exception:
        # Ignore duplicate/unsupported column errors so startup is not blocked.
        pass


def _ensure_column_has_default(sync_connection, table_name: str, column_name: str, default_value: str) -> None:
    """Set a default value on an existing column so inserts that omit it succeed.

    Legacy MySQL deployments may already have descriptive columns (e.g.
    ``subcategory_name``) defined as NOT NULL without a default. The ORM model
    does not map them, so inserts fail with
    ``Field 'subcategory_name' doesn't have a default value``. This only sets
    the default; it never changes nullability nor touches existing data, and it
    is safe to no-op on dialects that do not support ALTER COLUMN.
    """
    try:
        columns = _column_names(sync_connection, table_name)
    except Exception:
        return
    if column_name not in columns:
        return
    try:
        sync_connection.execute(
            text(f"ALTER TABLE {table_name} ALTER COLUMN {column_name} SET DEFAULT {default_value}")
        )
    except Exception:
        # Ignore: unsupported syntax on other dialects, or default already set.
        pass


def _ensure_subcategory_schema(sync_connection) -> None:
    """Create subcategory tables and add fields missing from the original migration."""
    from app.infrastructure.database.models import (
        Base,
        SubcategoryModel,
        SubcategoryOptionModel,
        DishSubcategoryModel,
        OrderItemSubcategorySelectionModel,
    )

    Base.metadata.create_all(
        sync_connection,
        tables=[
            SubcategoryModel.__table__,
            SubcategoryOptionModel.__table__,
            DishSubcategoryModel.__table__,
            OrderItemSubcategorySelectionModel.__table__,
        ],
    )

    # Subcategories: ensure is_active exists for legacy deployments.
    _add_column_if_missing(
        sync_connection, "subcategories", "is_active",
        "is_active BOOLEAN NOT NULL DEFAULT TRUE",
    )

    # Subcategory options: ensure sort_order exists for legacy deployments.
    _add_column_if_missing(
        sync_connection, "subcategory_options", "sort_order",
        "sort_order INTEGER NOT NULL DEFAULT 0",
    )

    # Order item selections: align legacy tables with the ORM model (BaseModel fields
    # plus the descriptive columns some legacy deployments keep NOT NULL).
    for column_name, ddl in (
        ("created_at", "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ("updated_at", "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"),
        ("deleted_at", "deleted_at DATETIME NULL"),
        ("created_by", "created_by INTEGER NULL"),
        ("updated_by", "updated_by INTEGER NULL"),
        ("subcategory_name", "subcategory_name VARCHAR(80) NOT NULL DEFAULT ''"),
        ("option_name", "option_name VARCHAR(80) NOT NULL DEFAULT ''"),
    ):
        _add_column_if_missing(
            sync_connection,
            "order_item_subcategory_selections",
            column_name,
            ddl,
        )

    # Ensure descriptive columns that already exist in legacy deployments carry a
    # default value, so inserts that omit them (the ORM model does not map them)
    # no longer fail with "Field 'subcategory_name' doesn't have a default value".
    _ensure_column_has_default(
        sync_connection,
        "order_item_subcategory_selections",
        "subcategory_name",
        "''",
    )
    _ensure_column_has_default(
        sync_connection,
        "order_item_subcategory_selections",
        "option_name",
        "''",
    )


async def ensure_subcategory_schema() -> None:
    """Ensure subcategory tables match the current ORM models."""
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_ensure_subcategory_schema)
    except Exception:
        # Never block application startup on schema repair failures.
        pass


async def ensure_users_table() -> None:
    """Crea la tabla de usuarios si no existe y asegura un usuario admin por defecto."""
    try:
        from app.infrastructure.database.models import Base
        from app.infrastructure.security.jwt_handler import hash_password

        async with engine.begin() as connection:
            def create_and_seed(sync_connection) -> None:
                from sqlalchemy import inspect, text

                inspector = inspect(sync_connection)

                # Crear la tabla users si no existe
                if "users" not in inspector.get_table_names():
                    Base.metadata.create_all(
                        sync_connection, tables=[UserModel.__table__]
                    )
                    print("✓ Tabla users creada")

                # Si la tabla está vacía, sembrar usuario admin por defecto
                result = sync_connection.execute(text("SELECT COUNT(*) FROM users"))
                count = result.scalar()
                if count == 0:
                    hashed = hash_password("admin123")
                    sync_connection.execute(
                        text(
                            "INSERT INTO users "
                            "(username, email, password_hash, full_name, role, is_active, created_at, updated_at) "
                            "VALUES (:username, :email, :password_hash, :full_name, :role, :is_active, NOW(), NOW())"
                        ),
                        {
                            "username": "admin",
                            "email": "admin@restaurant.com",
                            "password_hash": hashed,
                            "full_name": "Administrator",
                            "role": "ADMIN",
                            "is_active": True,
                        },
                    )
                    print("✓ Usuario admin creado (username: admin, password: admin123)")

            await connection.run_sync(create_and_seed)
    except Exception as e:
        print(f"Error asegurando tabla de usuarios: {e}")


async def ensure_user_role_constraint() -> None:
    """Agrega MONITOR al check constraint ck_user_role de la tabla users si falta."""
    try:
        async with engine.begin() as connection:
            def fix_constraint(sync_connection):
                from sqlalchemy import text as sa_text
                # Intentar dropar y recrear la constraint con MONITOR incluido
                try:
                    sync_connection.execute(sa_text("ALTER TABLE users DROP CHECK ck_user_role"))
                except Exception:
                    try:
                        sync_connection.execute(sa_text("ALTER TABLE users DROP CONSTRAINT ck_user_role"))
                    except Exception:
                        pass
                try:
                    sync_connection.execute(
                        sa_text("ALTER TABLE users ADD CONSTRAINT ck_user_role CHECK (role IN ('ADMIN', 'CAMARERO', 'CAJERO', 'MONITOR'))")
                    )
                except Exception:
                    pass

            await connection.run_sync(fix_constraint)
    except Exception:
        # No bloquear el arranque si falla
        pass


async def ensure_all_tables() -> None:
    """Crea todas las tablas del modelo que falten en la base de datos."""
    try:
        from app.infrastructure.database.models import Base

        async with engine.begin() as connection:
            def create_all(sync_connection):
                # create_all usa checkfirst=True por defecto, así que no falla
                # si la tabla ya existe; solo crea las que faltan.
                Base.metadata.create_all(sync_connection)

            await connection.run_sync(create_all)
            print("✓ Todas las tablas del modelo verificadas/creadas")
    except Exception as e:
        print(f"Error asegurando todas las tablas: {e}")


async def ensure_dishes_availability_column() -> None:
    """Ensure dishes uses Disponible/Agotado (is_available) and remove stock_quantity if it exists."""
    try:
        async with engine.begin() as connection:
            def get_columns(sync_connection):
                inspector = inspect(sync_connection)
                return inspector.get_columns("dishes")

            columns = await connection.run_sync(get_columns)
            # Ensure is_available exists
            if not column_exists(columns, "is_available"):
                await connection.execute(
                    text("ALTER TABLE dishes ADD COLUMN is_available BOOLEAN NOT NULL DEFAULT 1")
                )
            # Remove stock_quantity if it still exists (migrated to is_available)
            if column_exists(columns, "stock_quantity"):
                try:
                    await connection.execute(text("ALTER TABLE dishes DROP COLUMN stock_quantity"))
                except Exception:
                    pass
    except OperationalError as exc:
        if "Duplicate column name" in str(exc) or "already exists" in str(exc).lower():
            return
        pass
    except Exception:
        pass




# Backward compat alias
async def ensure_dishes_stock_column() -> None:
    await ensure_dishes_availability_column()


async def ensure_history_table() -> None:
    """Ensure the history_logs table exists (for deployments without alembic run)."""
    try:
        from app.infrastructure.database.models import Base
        async with engine.begin() as connection:
            def create_history(sync_connection):
                inspector = inspect(sync_connection)
                if "history_logs" in inspector.get_table_names():
                    return
                # Create via metadata
                Base.metadata.create_all(sync_connection, tables=[Base.metadata.tables["history_logs"]])

            await connection.run_sync(create_history)
    except Exception:
        # Table creation failures should not block startup; alembic will handle it
        pass


async def ensure_order_daily_columns() -> None:
    """Ensure orders table has daily_number and cycle_key for 22:00 Bogota reset."""
    try:
        async with engine.begin() as connection:
            def get_columns(sync_connection):
                inspector = inspect(sync_connection)
                return inspector.get_columns("orders")

            columns = await connection.run_sync(get_columns)
            if not column_exists(columns, "daily_number"):
                await connection.execute(text("ALTER TABLE orders ADD COLUMN daily_number INT NULL"))
            if not column_exists(columns, "cycle_key"):
                await connection.execute(text("ALTER TABLE orders ADD COLUMN cycle_key VARCHAR(20) NULL"))
            # Try to create indexes if not exist (ignore errors)
            try:
                await connection.execute(text("CREATE INDEX idx_daily_number ON orders (daily_number)"))
            except Exception:
                pass
            try:
                await connection.execute(text("CREATE INDEX idx_cycle_key ON orders (cycle_key)"))
            except Exception:
                pass
            try:
                await connection.execute(text("CREATE UNIQUE INDEX uq_cycle_daily_number ON orders (cycle_key, daily_number)"))
            except Exception:
                pass
    except OperationalError as exc:
        if "Duplicate column name" in str(exc) or "already exists" in str(exc).lower():
            return
        # Don't block startup on failure
        pass
    except Exception:
        pass


async def ensure_receipt_config_table() -> None:
    """Ensure receipt_config table exists."""
    try:
        from app.infrastructure.database.models import Base
        async with engine.begin() as connection:
            def create_table(sync_connection):
                inspector = inspect(sync_connection)
                if "receipt_config" in inspector.get_table_names():
                    return
                Base.metadata.create_all(sync_connection, tables=[Base.metadata.tables["receipt_config"]])
            await connection.run_sync(create_table)
            # Asegurar columnas de logo en BD para despliegues existentes sin migración.
            def ensure_logo_columns(sync_connection):
                from sqlalchemy import text as sa_text
                inspector = inspect(sync_connection)
                cols = {c["name"] for c in inspector.get_columns("receipt_config")}
                if "logo_data" not in cols:
                    try:
                        sync_connection.execute(sa_text("ALTER TABLE receipt_config ADD COLUMN logo_data LONGBLOB NULL"))
                    except Exception:
                        pass
                if "logo_content_type" not in cols:
                    try:
                        sync_connection.execute(sa_text("ALTER TABLE receipt_config ADD COLUMN logo_content_type VARCHAR(50) NULL"))
                    except Exception:
                        pass
            await connection.run_sync(ensure_logo_columns)
            # Asegurar registro por defecto id=1
            def ensure_row(sync_connection):
                from sqlalchemy import text as sa_text
                # Usa INSERT IGNORE para MySQL / INSERT OR IGNORE para SQLite
                try:
                    sync_connection.execute(sa_text("INSERT IGNORE INTO receipt_config (id, restaurant_name, footer_message) VALUES (1, 'RESTAURANTE', '¡Gracias por su visita!')"))
                except Exception:
                    try:
                        sync_connection.execute(sa_text("INSERT OR IGNORE INTO receipt_config (id, restaurant_name, footer_message) VALUES (1, 'RESTAURANTE', '¡Gracias por su visita!')"))
                    except Exception:
                        pass
            await connection.run_sync(ensure_row)
    except Exception:
        pass


async def ensure_order_paid_at_column() -> None:
    """Ensure orders table has paid_at column for PAGADO state."""
    try:
        async with engine.begin() as connection:
            def get_columns(sync_connection):
                inspector = inspect(sync_connection)
                return inspector.get_columns("orders")
            columns = await connection.run_sync(get_columns)
            if not column_exists(columns, "paid_at"):
                await connection.execute(text("ALTER TABLE orders ADD COLUMN paid_at DATETIME NULL"))
    except Exception:
        pass

async def ensure_order_pagado_status() -> None:
    """Ensure orders ck_order_status includes PAGADO. Fix for deployments without alembic."""
    try:
        async with engine.begin() as connection:
            def fix_constraint(sync_connection):
                from sqlalchemy import text as sa_text
                try:
                    sync_connection.execute(sa_text("ALTER TABLE orders DROP CHECK ck_order_status"))
                except Exception:
                    try:
                        sync_connection.execute(sa_text("ALTER TABLE orders DROP CONSTRAINT ck_order_status"))
                    except Exception:
                        pass
                try:
                    sync_connection.execute(sa_text("ALTER TABLE orders ADD CONSTRAINT ck_order_status CHECK (status IN ('PENDIENTE', 'NUEVO', 'EN_COCINA', 'COMPLETADO', 'ENTREGADO', 'CANCELADO', 'PAGADO'))"))
                except Exception:
                    pass
            await connection.run_sync(fix_constraint)
    except Exception:
        pass

async def ensure_dish_image_column() -> None:
    """Ensure dishes table has image_path column."""
    try:
        async with engine.begin() as connection:
            def get_columns(sync_connection):
                inspector = inspect(sync_connection)
                return inspector.get_columns("dishes")
            columns = await connection.run_sync(get_columns)
            if column_exists(columns, "image_path"):
                return
            await connection.execute(text("ALTER TABLE dishes ADD COLUMN image_path VARCHAR(255) NULL"))
    except OperationalError as exc:
        if "Duplicate column name" in str(exc) or "already exists" in str(exc).lower():
            return
        pass
    except Exception:
        pass


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Get database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()
