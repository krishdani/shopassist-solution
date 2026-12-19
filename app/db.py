import os
import psycopg
from pgvector.psycopg import register_vector
from dotenv import load_dotenv

load_dotenv()


def connect():
    conn = psycopg.connect(os.environ.get("DATABASE_URL", "postgresql://localhost/shopassist"), autocommit=False)
    try:
        register_vector(conn)
    except psycopg.ProgrammingError:       # first run, before the extension exists
        pass
    return conn
