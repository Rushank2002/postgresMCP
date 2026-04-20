import psycopg2
import psycopg2.extras
import json
import os
import re
import hashlib
from datetime import datetime
from dotenv import load_dotenv
from mcp.server import Server
from mcp.types import Tool, TextContent

load_dotenv()

# =========================
# CONFIG
# =========================

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     os.getenv("DB_PORT", "5432"),
    "dbname":   os.getenv("DB_NAME"),
    "user":     os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}

MAX_LIMIT = 100
MAX_FILTERS = 5
STATEMENT_TIMEOUT_MS = 5000

VALID_IDENTIFIER = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

ALLOWED_AGGS = {"SUM", "AVG", "COUNT", "MIN", "MAX"}
ALLOWED_PERIODS = {"day", "month", "year"}
ALLOWED_OPERATORS = {"=", ">", "<", ">=", "<="}

ALLOWED_TABLES = {
    "sales_summary": ["region", "total_sales", "order_count", "status"],
    "orders_safe": ["order_id", "amount", "status", "created_at"],
    "users_safe": ["user_token", "city", "signup_date"]
}

BLOCKED_PATTERNS = [
    "full phone", "complete number", "raw data",
    "all columns", "unmasked", "card number", "payment details"
]

LOG_FILE = "query_audit.log"

# =========================
# APP
# =========================

app = Server("final-llm-safe-mcp")

# =========================
# DB
# =========================

def get_conn():
    conn = psycopg2.connect(**DB_CONFIG)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = {STATEMENT_TIMEOUT_MS}")
    return conn


def run_query(sql, params=None):
    log_query(sql, params)
    with get_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

# =========================
# LOGGING (SAFE)
# =========================

def safe_params(params):
    if not params:
        return params
    return ["***" for _ in params]


def log_query(sql, params):
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps({
            "timestamp": datetime.utcnow().isoformat(),
            "sql": sql,
            "params": safe_params(params)
        }) + "\n")

# =========================
# VALIDATION
# =========================

def validate_identifier(val, name):
    if not val or not VALID_IDENTIFIER.match(val):
        raise ValueError(f"Invalid {name}")
    return val


def validate_table(table):
    if table not in ALLOWED_TABLES:
        raise ValueError(f"Access denied: {table}")
    return table


def validate_columns(table, cols):
    allowed = ALLOWED_TABLES[table]
    for c in cols:
        if c not in allowed:
            raise ValueError(f"Column not allowed: {c}")
    return cols


def validate_agg(agg):
    agg = agg.upper()
    if agg not in ALLOWED_AGGS:
        raise ValueError("Invalid aggregation")
    return agg


def validate_period(period):
    if period not in ALLOWED_PERIODS:
        raise ValueError("Invalid period")
    return period


def validate_intent(text):
    if not text:
        return
    t = str(text).lower()
    for p in BLOCKED_PATTERNS:
        if p in t:
            raise ValueError("Sensitive request blocked")

# =========================
# FILTERS (ADVANCED SAFE)
# =========================

def validate_filters(table, filters):
    if not filters:
        return [], []

    if len(filters) > MAX_FILTERS:
        raise ValueError("Too many filters")

    where, params = [], []

    for col, val in filters.items():
        col = validate_identifier(col, "filter column")
        validate_columns(table, [col])

        if not isinstance(val, dict):
            where.append(f"{col} = %s")
            params.append(val)
        else:
            op = val.get("op", "=")
            v = val.get("value")

            if op not in ALLOWED_OPERATORS:
                raise ValueError(f"Invalid operator: {op}")

            where.append(f"{col} {op} %s")
            params.append(v)

    return where, params

# =========================
# TOKENIZATION
# =========================

def tokenize(v):
    if not v:
        return v
    return "tok_" + hashlib.sha256(str(v).encode()).hexdigest()[:10]


def apply_tokenization(rows):
    for r in rows:
        if "order_id" in r:
            r["order_id"] = tokenize(r["order_id"])
        if "user_token" in r:
            r["user_token"] = tokenize(r["user_token"])
    return rows

# =========================
# OUTPUT
# =========================

def json_out(data):
    if isinstance(data, list):
        data = apply_tokenization(data)
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]

# =========================
# TOOLS
# =========================

@app.list_tools()
async def list_tools():
    return [
        Tool(name="list_datasets", description="List safe datasets", inputSchema={"type": "object", "properties": {}}),

        Tool(name="get_metrics", description="Aggregated metrics", inputSchema={
            "type": "object",
            "properties": {
                "table_name": {"type": "string"},
                "metric": {"type": "string"},
                "agg": {"type": "string"},
                "group_by": {"type": "string"},
                "filters": {"type": "object"},
                "limit": {"type": "integer"}
            },
            "required": ["table_name", "metric"]
        }),

        Tool(name="time_series", description="Trend analysis", inputSchema={
            "type": "object",
            "properties": {
                "table_name": {"type": "string"},
                "date_col": {"type": "string"},
                "value_col": {"type": "string"},
                "agg": {"type": "string"},
                "period": {"type": "string"},
                "filters": {"type": "object"}
            },
            "required": ["table_name", "date_col", "value_col"]
        }),

        Tool(name="sample_records", description="Safe sample", inputSchema={
            "type": "object",
            "properties": {
                "table_name": {"type": "string"},
                "limit": {"type": "integer"}
            },
            "required": ["table_name"]
        })
    ]

# =========================
# TOOL EXECUTION
# =========================

@app.call_tool()
async def call_tool(name, arguments):
    try:
        validate_intent(json.dumps(arguments))

        # -------------------------
        # SCHEMA
        # -------------------------
        if name == "list_datasets":
            return json_out(ALLOWED_TABLES)

        # -------------------------
        # METRICS
        # -------------------------
        elif name == "get_metrics":
            t = validate_table(arguments["table_name"])
            metric = validate_identifier(arguments["metric"], "metric")
            agg = validate_agg(arguments.get("agg", "SUM"))
            group_by = arguments.get("group_by")
            filters = arguments.get("filters", {})
            limit = min(int(arguments.get("limit", 50)), MAX_LIMIT)

            validate_columns(t, [metric] + ([group_by] if group_by else []))

            where, params = validate_filters(t, filters)
            w = "WHERE " + " AND ".join(where) if where else ""

            if group_by:
                group_by = validate_identifier(group_by, "group_by")
                sql = f"""
                    SELECT {group_by},
                           {agg}({metric}) as value
                    FROM {t}
                    {w}
                    GROUP BY {group_by}
                    ORDER BY value DESC
                    LIMIT {limit}
                """
            else:
                sql = f"""
                    SELECT {agg}({metric}) as value
                    FROM {t}
                    {w}
                """

            return json_out(run_query(sql, params))

        # -------------------------
        # TIME SERIES
        # -------------------------
        elif name == "time_series":
            t = validate_table(arguments["table_name"])
            dcol = validate_identifier(arguments["date_col"], "date_col")
            vcol = validate_identifier(arguments["value_col"], "value_col")
            agg = validate_agg(arguments.get("agg", "SUM"))
            period = validate_period(arguments.get("period", "month"))
            filters = arguments.get("filters", {})

            validate_columns(t, [dcol, vcol])

            where, params = validate_filters(t, filters)
            w = "WHERE " + " AND ".join(where) if where else ""

            sql = f"""
                SELECT DATE_TRUNC('{period}', {dcol}) as period,
                       {agg}({vcol}) as value
                FROM {t}
                {w}
                GROUP BY period
                ORDER BY period
            """

            return json_out(run_query(sql, params))

        # -------------------------
        # SAMPLE
        # -------------------------
        elif name == "sample_records":
            t = validate_table(arguments["table_name"])
            cols = ALLOWED_TABLES[t]
            limit = min(int(arguments.get("limit", 20)), MAX_LIMIT)

            sql = f"""
                SELECT {', '.join(cols)}
                FROM {t}
                TABLESAMPLE SYSTEM (1)
                LIMIT {limit}
            """

            rows = run_query(sql)

            if not rows:
                fallback_sql = f"""
                    SELECT {', '.join(cols)}
                    FROM {t}
                    LIMIT {limit}
                """
                rows = run_query(fallback_sql)

            return json_out(rows)

        return json_out({"error": "Unknown tool"})

    except Exception as e:
        return json_out({"error": str(e)})

# =========================
# RUN
# =========================

if __name__ == "__main__":
    from mcp.server.stdio import stdio_server
    import asyncio

    async def main():
        async with stdio_server() as (r, w):
            await app.run(r, w, app.create_initialization_options())

    asyncio.run(main())