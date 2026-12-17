"""
将 text2sql_data/output 下的 CSV 文件导入到 chemical_stocks.db（SQLite）

用法：
    python -m scripts.import_csv_to_text2sql
    配置 TEXT2SQL_CSV_DIR 和 TEXT2SQL_IMPORT_PATH，目标必须不存在。

CSV → 数据库表映射（与 schema.json 一致）：
    financials.csv      → financials
    balance_sheet.csv   → balance_sheet
    cash_flow.csv       → cash_flow
    industry_metrics.csv → industry_metrics
    stock_basic.csv     → stock_basic
"""

import csv
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

# 配置
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CSV_DIR = Path(os.getenv("TEXT2SQL_CSV_DIR", DATA_DIR / "csv"))
DB_PATH = Path(os.getenv("TEXT2SQL_IMPORT_PATH", DATA_DIR / "chemical_stocks.db"))

# CSV 文件名 → 表名
TABLE_MAP = {
    "financials.csv": "financials",
    "balance_sheet.csv": "balance_sheet",
    "cash_flow.csv": "cash_flow",
    "industry_metrics.csv": "industry_metrics",
    "stock_basic.csv": "stock_basic",
}

# 数值列（需要在 SQLite 中存为 REAL 而非 TEXT）
NUMERIC_COLUMNS = {
    "financials": [
        "revenue", "revenue_yoy", "net_profit", "net_profit_yoy",
        "gross_profit", "gross_margin", "net_margin", "roe", "roa",
        "eps", "operating_profit", "rd_expense",
    ],
    "balance_sheet": [
        "total_assets", "total_liabilities", "equity",
        "current_assets", "current_liabilities", "debt_ratio",
        "current_ratio", "fixed_assets", "construction_in_progress",
    ],
    "cash_flow": [
        "operating_cf", "investing_cf", "financing_cf",
        "free_cash_flow", "capex", "dividend_paid",
    ],
    "industry_metrics": [
        "industry_rank", "industry_avg_revenue", "industry_avg_roe",
        "industry_avg_gross_margin", "relative_strength",
        "peer_count", "market_share",
    ],
    "stock_basic": [
        "market_cap",
    ],
}


def infer_column_type(col_name: str, table_name: str) -> str:
    """推断列类型：NUMERIC 列用 REAL，否则用 TEXT"""
    if col_name in NUMERIC_COLUMNS.get(table_name, []):
        return "REAL"
    if col_name in ("fiscal_year", "quarter"):
        return "INTEGER"
    return "TEXT"


def import_csv_to_sqlite():
    if not CSV_DIR.is_dir():
        raise FileNotFoundError(CSV_DIR)
    if DB_PATH.exists():
        raise FileExistsError(f"拒绝覆盖已有数据库，请指定新的 TEXT2SQL_IMPORT_PATH: {DB_PATH}")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DB_PATH.parent) as temp:
        staged = Path(temp) / "staged.db"
        with closing(sqlite3.connect(staged)) as conn:
            total_rows = _populate(conn)
            if not total_rows or conn.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("导入为空或完整性校验失败")
        # 同一文件系统原子发布，目标被并发创建时也不会覆盖。
        os.link(staged, DB_PATH)
    print(f"[DONE] {total_rows} rows -> {DB_PATH}")


def _populate(conn):
    cursor = conn.cursor()

    total_rows = 0

    for csv_file, table_name in TABLE_MAP.items():
        csv_path = CSV_DIR / csv_file
        if not csv_path.exists():
            print(f"[SKIP] {csv_file} 不存在")
            continue

        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames

            if not headers:
                print(f"[SKIP] {csv_file} 为空")
                continue

            if any(not h.strip() or '"' in h for h in headers):
                raise ValueError(f"无效列名: {csv_file}")
            # 构造 CREATE TABLE
            col_defs = []
            for col in headers:
                col_type = infer_column_type(col.strip(), table_name)
                col_defs.append(f'"{col.strip()}" {col_type}')

            create_sql = f'CREATE TABLE IF NOT EXISTS "{table_name}" ({", ".join(col_defs)})'
            cursor.execute(create_sql)

            # 插入数据
            placeholders = ", ".join(["?" for _ in headers])
            columns = ", ".join(f'"{h.strip()}"' for h in headers)
            insert_sql = f'INSERT INTO "{table_name}" ({columns}) VALUES ({placeholders})'

            rows = []
            for row in reader:
                values = []
                for col_name in headers:
                    raw = row[col_name].strip()
                    col_type = infer_column_type(col_name.strip(), table_name)
                    if col_type in ("REAL", "INTEGER"):
                        try:
                            values.append(float(raw) if raw else 0.0)
                        except ValueError:
                            values.append(0.0)
                    else:
                        values.append(raw)
                rows.append(tuple(values))

            if rows:
                cursor.executemany(insert_sql, rows)

            print(f"[OK] {csv_file} -> {table_name}: {len(rows)} rows")
            total_rows += len(rows)

    conn.commit()

    # 创建索引以加速查询
    for table_name in TABLE_MAP.values():
        try:
            cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_code ON "{table_name}" (stock_code)')
        except sqlite3.OperationalError:
            pass  # 表可能没有 stock_code 列
        try:
            if table_name != "stock_basic":
                cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_year ON "{table_name}" (fiscal_year)')
        except sqlite3.OperationalError:
            pass

    conn.commit()
    return total_rows


if __name__ == "__main__":
    import_csv_to_sqlite()
