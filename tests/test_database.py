from sqlalchemy import text


def test_rows_round_trip_and_text_is_case_sensitive(app):
    with app.extensions["engine"].begin() as conn:
        conn.execute(text("CREATE TEMPORARY TABLE t (code VARCHAR(9) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO t VALUES ('abc'), ('ABC')"))
        rows = set(conn.scalars(text("SELECT code FROM t")))
        conn.execute(text("DROP TEMPORARY TABLE t"))
    assert rows == {"abc", "ABC"}
