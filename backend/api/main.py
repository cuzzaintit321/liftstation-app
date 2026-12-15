from contextlib import closing
import os

from fastapi import FastAPI, HTTPException
import psycopg2
from psycopg2.extras import RealDictCursor

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def get_db_connection():
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "db"),
        database=os.getenv("DB_NAME", "liftstations_data"),
        user=os.getenv("DB_USER", "lift_mechanic"),
        password=os.environ["DB_PASS"],
        connect_timeout=3,
        options="-c statement_timeout=5000 -c default_transaction_read_only=on",
    )


def query(sql):
    try:
        with closing(get_db_connection()) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(sql)
                return cursor.fetchall()
    except psycopg2.Error as exc:
        raise HTTPException(503, "Database unavailable") from exc


@app.get("/api/ready")
def ready():
    query("SELECT station_number, station_name, latitude, longitude FROM stations LIMIT 0")
    return {"ready": True}


@app.get("/api/stations")
def get_stations():
    return query("SELECT station_number, station_name, latitude, longitude FROM stations ORDER BY station_number ASC")
