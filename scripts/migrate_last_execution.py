"""
迁移脚本：为 test_cases 表添加 last_execution 字段（允许为空，记录用例最后一次被执行的时间）
用法：python scripts/migrate_last_execution.py
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

from sqlalchemy import text
from app.database import engine, SCHEMA


def _column_exists(conn, table, column):
    result = conn.execute(text(f"""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = '{SCHEMA}'
          AND table_name = '{table}'
          AND column_name = '{column}'
    """))
    return result.fetchone() is not None


def migrate():
    with engine.connect() as conn:
        if not _column_exists(conn, 'test_cases', 'last_execution'):
            conn.execute(text(f"ALTER TABLE {SCHEMA}.test_cases ADD COLUMN last_execution TIMESTAMP"))
            print("Added column: test_cases.last_execution (TIMESTAMP, nullable)")
        else:
            print("Column test_cases.last_execution already exists, skipping.")
        conn.commit()
    print("Migration complete.")


if __name__ == "__main__":
    migrate()
