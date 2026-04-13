
import psycopg2
import psycopg2.extras
import json
import os
from dotenv import load_dotenv
from mcp.server import Server
from mcp.types import Tool, TextContent

load_dotenv()
import sys
# print("Python executable:", sys.executable, file=sys.stderr)

DB_CONFIG = {
    "host":     os.getenv("DB_HOST", "localhost"),
    "port":     os.getenv("DB_PORT", "5432"),
    "dbname":   os.getenv("DB_NAME"),
    "user":     os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}

app = Server("abctrainings-mcp")

def get_conn():
    return psycopg2.connect(**DB_CONFIG)

def run_query(sql, params=None):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

def json_out(data):
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


@app.list_tools()
async def list_tools():
    return [
        Tool(
            name="list_tables",
            description="List all tables with approximate row counts",
            inputSchema={"type": "object", "properties": {}}
        ),
        Tool(
            name="describe_table",
            description="Show columns, types and nullability for a table",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"}
                },
                "required": ["table_name"]
            }
        ),
        Tool(
            name="summary_stats",
            description="Row counts optionally grouped by a column with optional date range filter",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"},
                    "group_by":   {"type": "string"},
                    "date_col":   {"type": "string"},
                    "date_from":  {"type": "string"},
                    "date_to":    {"type": "string"}
                },
                "required": ["table_name"]
            }
        ),
        Tool(
            name="filtered_rows",
            description="Fetch rows with optional filters, date range, ordering and limit",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"},
                    "filters":    {"type": "object"},
                    "date_col":   {"type": "string"},
                    "date_from":  {"type": "string"},
                    "date_to":    {"type": "string"},
                    "order_by":   {"type": "string"},
                    "limit":      {"type": "integer"}
                },
                "required": ["table_name"]
            }
        ),
        Tool(
            name="raw_lookup",
            description="Look up records by any column value",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"},
                    "lookup_col": {"type": "string"},
                    "lookup_val": {"type": "string"}
                },
                "required": ["table_name", "lookup_col", "lookup_val"]
            }
        ),
        Tool(
            name="chart_data",
            description="Time-series aggregation by day/month/year for charts",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"},
                    "date_col":   {"type": "string"},
                    "value_col":  {"type": "string"},
                    "agg":        {"type": "string"},
                    "period":     {"type": "string"},
                    "group_by":   {"type": "string"},
                    "date_from":  {"type": "string"},
                    "date_to":    {"type": "string"}
                },
                "required": ["table_name", "date_col", "value_col"]
            }
        ),
        Tool(
            name="full_report",
            description="Complete report with total rows, date coverage and recent records",
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {"type": "string"},
                    "date_col":   {"type": "string"},
                    "date_from":  {"type": "string"},
                    "date_to":    {"type": "string"}
                },
                "required": ["table_name"]
            }
        ),
    ]


@app.call_tool()
async def call_tool(name, arguments):

    if name == "list_tables":
        rows = run_query("""
            SELECT t.table_name,
                   (SELECT reltuples::bigint
                    FROM pg_class r JOIN pg_namespace n ON r.relnamespace=n.oid
                    WHERE n.nspname='public' AND r.relname=t.table_name) AS approx_rows
            FROM information_schema.tables t
            WHERE t.table_schema='public' AND t.table_type='BASE TABLE'
            ORDER BY t.table_name
        """)
        return json_out(rows)

    elif name == "describe_table":
        rows = run_query("""
            SELECT column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema='public' AND table_name=%s
            ORDER BY ordinal_position
        """, (arguments["table_name"],))
        return json_out(rows)

    elif name == "summary_stats":
        t         = arguments["table_name"]
        group_by  = arguments.get("group_by")
        date_col  = arguments.get("date_col")
        date_from = arguments.get("date_from")
        date_to   = arguments.get("date_to")
        where, params = [], []
        if date_from and date_col:
            where.append(f"{date_col} >= %s"); params.append(date_from)
        if date_to and date_col:
            where.append(f"{date_col} <= %s"); params.append(date_to)
        w   = ("WHERE " + " AND ".join(where)) if where else ""
        sel = (group_by + ", ") if group_by else ""
        grp = ("GROUP BY " + group_by) if group_by else ""
        sql = f"SELECT {sel}COUNT(*) AS total_rows FROM {t} {w} {grp} ORDER BY total_rows DESC LIMIT 200"
        return json_out(run_query(sql, params or None))

    elif name == "filtered_rows":
        t         = arguments["table_name"]
        filters   = arguments.get("filters", {})
        date_col  = arguments.get("date_col")
        date_from = arguments.get("date_from")
        date_to   = arguments.get("date_to")
        order_by  = arguments.get("order_by", "1")
        limit     = int(arguments.get("limit", 100))
        where, params = [], []
        for col, val in filters.items():
            where.append(f"{col} = %s"); params.append(val)
        if date_from and date_col:
            where.append(f"{date_col} >= %s"); params.append(date_from)
        if date_to and date_col:
            where.append(f"{date_col} <= %s"); params.append(date_to)
        w   = ("WHERE " + " AND ".join(where)) if where else ""
        sql = f"SELECT * FROM {t} {w} ORDER BY {order_by} LIMIT {limit}"
        return json_out(run_query(sql, params or None))

    elif name == "raw_lookup":
        t   = arguments["table_name"]
        col = arguments["lookup_col"]
        val = arguments["lookup_val"]
        return json_out(run_query(f"SELECT * FROM {t} WHERE {col} = %s LIMIT 20", (val,)))

    elif name == "chart_data":
        t         = arguments["table_name"]
        dcol      = arguments["date_col"]
        vcol      = arguments["value_col"]
        agg       = arguments.get("agg", "sum").upper()
        period    = arguments.get("period", "month")
        group_by  = arguments.get("group_by")
        date_from = arguments.get("date_from")
        date_to   = arguments.get("date_to")
        where, params = [], []
        if date_from:
            where.append(f"{dcol} >= %s"); params.append(date_from)
        if date_to:
            where.append(f"{dcol} <= %s"); params.append(date_to)
        w     = ("WHERE " + " AND ".join(where)) if where else ""
        extra = (", " + group_by) if group_by else ""
        sql   = f"""
            SELECT DATE_TRUNC('{period}', {dcol}) AS period{extra},
                   {agg}({vcol}) AS value
            FROM {t} {w}
            GROUP BY period{extra}
            ORDER BY period
        """
        return json_out(run_query(sql, params or None))

    elif name == "full_report":
        t         = arguments["table_name"]
        date_col  = arguments.get("date_col")
        date_from = arguments.get("date_from")
        date_to   = arguments.get("date_to")
        where, params = [], []
        if date_from and date_col:
            where.append(f"{date_col} >= %s"); params.append(date_from)
        if date_to and date_col:
            where.append(f"{date_col} <= %s"); params.append(date_to)
        w      = ("WHERE " + " AND ".join(where)) if where else ""
        total  = run_query(f"SELECT COUNT(*) AS total FROM {t} {w}", params or None)
        sample = run_query(f"SELECT * FROM {t} {w} ORDER BY 1 DESC LIMIT 10", params or None)
        minmax = []
        if date_col:
            minmax = run_query(
                f"SELECT MIN({date_col}) AS earliest, MAX({date_col}) AS latest FROM {t} {w}",
                params or None
            )
        return json_out({
            "table":         t,
            "filters":       {"date_from": date_from, "date_to": date_to},
            "total_rows":    total[0]["total"],
            "date_coverage": minmax[0] if minmax else None,
            "sample":        sample
        })

    return json_out({"error": f"Unknown tool: {name}"})


if __name__ == "__main__":
    from mcp.server.stdio import stdio_server
    import asyncio
    import sys

    # print(f"i have started { sys.stderr},i have started")
    async def main():
        # print(f"at point 1 {sys.stderr} at point 1")
        async with stdio_server() as (read_stream, write_stream):
            # print(f"at point 2{sys.stderr} at point 2")
            await app.run(read_stream, write_stream, app.create_initialization_options())
            # print("at point 3", file=sys.stderr)

    asyncio.run(main())
    # '@ | Out-File -FilePath "C:\Users\Admin\Desktop\MCP\mcp_server.py" -Encoding UTF8