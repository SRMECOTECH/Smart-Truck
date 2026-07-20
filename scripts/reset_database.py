"""
Reset the smart_truck database (Phase 1 — TTA reorganisation).

Drops the smart_truck database, recreates it, then applies:
  1. migrations/schema.sql      (legacy tables — existing APIs/UI keep working)
  2. migrations/schema_tta.sql  (new TTA trips + trip-wise GPS tables)

Usage:
    python scripts/reset_database.py            # asks for confirmation
    python scripts/reset_database.py --yes      # no prompt
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import pymysql  # noqa: E402
from config.settings import settings  # noqa: E402


def apply_sql_file(conn, path: Path) -> int:
    sql = path.read_text(encoding="utf-8")
    sql = "\n".join(ln for ln in sql.splitlines() if not ln.strip().startswith("--"))
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    conn.commit()
    return len(statements)


def main():
    if "--yes" not in sys.argv:
        answer = input(
            f"This will DROP DATABASE `{settings.DB_NAME}` on "
            f"{settings.DB_HOST}:{settings.DB_PORT} and recreate it. Continue? [y/N] "
        )
        if answer.strip().lower() not in ("y", "yes"):
            print("Aborted.")
            return

    conn = pymysql.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        with conn.cursor() as cur:
            print(f"Dropping database {settings.DB_NAME} ...")
            cur.execute(f"DROP DATABASE IF EXISTS {settings.DB_NAME}")
            print(f"Creating database {settings.DB_NAME} ...")
            cur.execute(
                f"CREATE DATABASE {settings.DB_NAME} "
                f"CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        conn.commit()

        for name in ("schema.sql", "schema_tta.sql"):
            path = PROJECT_ROOT / "migrations" / name
            n = apply_sql_file(conn, path)
            print(f"Applied {name}: {n} statements")

        with conn.cursor() as cur:
            cur.execute(f"USE {settings.DB_NAME}")
            cur.execute("SHOW TABLES")
            tables = [r[0] for r in cur.fetchall()]
        print(f"\nDone. {len(tables)} tables:")
        for t in sorted(tables):
            print(f"  - {t}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
