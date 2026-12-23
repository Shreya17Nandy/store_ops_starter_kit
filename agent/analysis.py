import re
import sqlite3

FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|truncate)\b",
    re.IGNORECASE,
)


class ReadOnlyStoreAnalytics:
    def __init__(self, products: list[dict], metrics: list[dict]) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._load_tables(products, metrics)

    def _load_tables(self, products: list[dict], metrics: list[dict]) -> None:
        self.conn.execute(
            """
            CREATE TABLE products (
                id TEXT,
                sku TEXT,
                name TEXT,
                category TEXT,
                price REAL,
                unit_cost REAL,
                stock INTEGER,
                status TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE metrics (
                date TEXT,
                product_id TEXT,
                sku TEXT,
                category TEXT,
                sessions INTEGER,
                orders INTEGER,
                units INTEGER,
                revenue REAL
            )
            """
        )

        for p in products:
            self.conn.execute(
                "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    p.get("id") or p.get("product_id"),
                    p.get("sku"),
                    p.get("name"),
                    p.get("category"),
                    p.get("price"),
                    p.get("unit_cost"),
                    p.get("stock", p.get("inventory")),
                    p.get("status"),
                ),
            )

        rows = metrics.get("metrics", metrics) if isinstance(metrics, dict) else metrics
        for m in rows:
            self.conn.execute(
                "INSERT INTO metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    m.get("date"),
                    m.get("product_id"),
                    m.get("sku"),
                    m.get("category"),
                    m.get("sessions"),
                    m.get("orders"),
                    m.get("units"),
                    m.get("revenue"),
                ),
            )
        self.conn.commit()

    def query(self, sql: str, max_rows: int = 50) -> list[dict]:
        cleaned = sql.strip().rstrip(";")
        if not re.match(r"^(select|with)\b", cleaned, re.IGNORECASE):
            raise ValueError("Only SELECT or WITH queries are allowed.")
        if ";" in cleaned or FORBIDDEN_SQL.search(cleaned):
            raise ValueError("Forbidden SQL keyword or multi-statement detected.")

        cursor = self.conn.execute(cleaned)
        cols = [d[0] for d in cursor.description] if cursor.description else []
        rows = cursor.fetchmany(max_rows)
        return [dict(zip(cols, r)) for r in rows]
