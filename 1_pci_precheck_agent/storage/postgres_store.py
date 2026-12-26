"""Postgres connection pool, plus LangGraph's Postgres checkpointer and store.

- PostgresSaver saves the graph state after every step, per thread_id: a review can pause at interrupt()
  and resume later, even after Streamlit restarts.
- PostgresStore is LangGraph's long-term memory (key-value by namespace). It holds client history:
  what each client (runs.client_id) submitted before and which prechecks failed (agent/memory.py).

Both create their own tables on first use (setup()). Start the database with:  docker compose up -d
Our own tables (runs, feedback, corrections, documents) are in storage/pg_records.py and use this pool.
The vector store (components/vector_store.py) is LangChain's PGVector, which opens its own SQLAlchemy
connections to the same database.
"""

from functools import lru_cache

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.store.postgres import PostgresStore
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from config import POSTGRES_URL


# lru_cache(maxsize=1) on all three functions: each object is created once per process and shared.
@lru_cache(maxsize=1)
def get_pool() -> ConnectionPool:
    """A connection pool keeps a few database connections open and lends them out. Opening a new
    connection for every query is slow, and parallel nodes (and Streamlit's threads) need several at once."""
    # min_size=1: always keep one connection open; max_size=10: never more than 10 at a time
    # timeout=10: wait at most 10 s for a free connection
    # autocommit + prepare_threshold=0 are what LangGraph's Postgres classes expect
    # row_factory=dict_row: query results come back as dicts ({"thread_id": ...}) instead of tuples
    # check: test a connection before handing it out, so one that died when Postgres restarted is replaced
    # instead of failing the query (matters for long-running processes such as the review worker)
    pool = ConnectionPool(POSTGRES_URL, min_size=1, max_size=10, open=True, timeout=10,
                          check=ConnectionPool.check_connection,
                          kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
    pool.wait(timeout=10)  # fail fast with a clear error if Docker/Postgres isn't running
    return pool


@lru_cache(maxsize=1)
def get_checkpointer() -> PostgresSaver:
    """Short-term memory: the state of each review (thread), saved after every step."""
    saver = PostgresSaver(get_pool())
    saver.setup()  # creates LangGraph's checkpoint tables if they don't exist yet (safe to repeat)
    return saver


@lru_cache(maxsize=1)
def get_store() -> PostgresStore:
    """Long-term memory shared by all reviews (client history)."""
    store = PostgresStore(get_pool())
    store.setup()  # creates the `store` table if it doesn't exist yet
    return store
