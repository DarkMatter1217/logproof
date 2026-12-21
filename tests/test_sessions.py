from datetime import datetime

from logproof.ingest import BUILD_SESSIONS_SQL, IngestReport, build_sessions


def _insert_lines(conn, rows):
    conn.cursor().executemany(
        "INSERT INTO lines (line_id, ts, pid, level, component, content, block_id, template_id) "
        "VALUES (%s, %s, 1, 'INFO', 'c', 'm', %s, %s)",
        rows,
    )


def test_sessions_group_by_block_and_keep_line_order(pg_schema):
    t = datetime(2008, 11, 9, 20, 0, 0)
    _insert_lines(pg_schema, [
        (1, t, "blk_1", 10),
        (2, t, "blk_2", 11),
        (3, t.replace(second=5), "blk_1", 12),
        (4, t.replace(second=9), "blk_1", 10),
    ])
    pg_schema.execute("INSERT INTO labels VALUES ('blk_1', 'Anomaly'), ('blk_2', 'Normal')")
    pg_schema.execute(BUILD_SESSIONS_SQL)
    rows = pg_schema.execute(
        "SELECT block_id, first_line_id, last_line_id, n_lines, is_anomaly, event_seq, last_ts "
        "FROM sessions ORDER BY block_id"
    ).fetchall()
    assert rows[0][:6] == ("blk_1", 1, 4, 3, True, [10, 12, 10])
    assert rows[0][6] == t.replace(second=9)
    assert rows[1][:6] == ("blk_2", 2, 2, 1, False, [11])


def test_build_sessions_reports_missing_labels(pg_schema):
    t = datetime(2008, 11, 9)
    _insert_lines(pg_schema, [(1, t, "blk_1", 1), (2, t, "blk_9", 1)])
    pg_schema.execute("INSERT INTO labels VALUES ('blk_1', 'Normal'), ('blk_5', 'Anomaly')")
    report = IngestReport()
    build_sessions(pg_schema, report)
    assert report.sessions == 1
    assert report.blocks_without_label == 1   # blk_9 is in the log but has no label
    assert report.labels_without_lines == 1   # blk_5 has a label but no lines
