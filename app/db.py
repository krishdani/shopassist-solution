import os
import psycopg
from pgvector.psycopg import register_vector
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))


def connect():
    conn = psycopg.connect(os.environ.get("DATABASE_URL", "postgresql://localhost/shopassist"), autocommit=False,
                           prepare_threshold=None)        # Neon's pooler: no server-side prepared statements
    conn.execute("set search_path to public")
    try:
        register_vector(conn)
    except psycopg.ProgrammingError:       # first run, before the extension exists
        pass
    return conn
