"""Provide the registered private sports schema to the original source-level regression cases."""

import pytest

from tests.test_sports_paper_runtime_adoption import db, native


@pytest.fixture
def connect(db):
    open_connection, _ = db

    def connect_test(*, read_only=False):
        connection = open_connection()
        connection.execute("SET search_path = football_notify, pg_catalog")
        if read_only:
            connection.execute("SET default_transaction_read_only = on")
        return connection

    return connect_test


@pytest.fixture
def research_connect(connect):
    # The historic research fixtures started with no account or position tables.
    with connect() as connection:
        connection.execute("DROP TABLE football_notify.sports_portfolio_position, football_notify.sports_portfolio_account")
    return connect
