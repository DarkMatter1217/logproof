-- LogProof: documented SQL queries (FR3).
-- Run them all with `uv run logproof queries`; the output goes to results/sql_queries.md.
-- Each query starts with a "-- name:" line and a short description.

-- name: session_size_by_label
-- How long are normal and failed sessions? Medians and the 95th percentile of
-- lines per block, split by label.
SELECT CASE WHEN is_anomaly THEN 'Anomaly' ELSE 'Normal' END AS label,
       count(*)                                                  AS sessions,
       round(avg(n_lines), 1)                                    AS avg_lines,
       percentile_cont(0.5)  WITHIN GROUP (ORDER BY n_lines)     AS median_lines,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY n_lines)     AS p95_lines,
       max(n_lines)                                              AS max_lines
FROM sessions
GROUP BY is_anomaly
ORDER BY label;

-- name: templates_over_represented_in_failures
-- Which templates show up far more often in failed sessions than in normal
-- ones? "lift" is the share of failed sessions containing the template divided
-- by the share of normal sessions containing it. RANK() is a window function.
WITH per_session AS (
    SELECT DISTINCT s.block_id, s.is_anomaly, e.template_id
    FROM sessions s
    CROSS JOIN LATERAL unnest(s.event_seq) AS e(template_id)
),
totals AS (
    SELECT count(*) FILTER (WHERE is_anomaly) AS n_anom,
           count(*) FILTER (WHERE NOT is_anomaly) AS n_norm
    FROM sessions
),
shares AS (
    SELECT p.template_id,
           count(*) FILTER (WHERE p.is_anomaly)::float     / t.n_anom AS share_anom,
           count(*) FILTER (WHERE NOT p.is_anomaly)::float / t.n_norm AS share_norm
    FROM per_session p CROSS JOIN totals t
    GROUP BY p.template_id, t.n_anom, t.n_norm
)
SELECT RANK() OVER (ORDER BY COALESCE(share_anom / NULLIF(share_norm, 0), 1e12) DESC,
                           share_anom DESC)                        AS rank,
       sh.template_id,
       round(sh.share_anom::numeric, 4)                                   AS share_of_failed,
       round(sh.share_norm::numeric, 6)                                   AS share_of_normal,
       CASE WHEN sh.share_norm = 0 THEN 'only in failures'
            ELSE round((sh.share_anom / sh.share_norm)::numeric, 1)::text END AS lift,
       left(tp.template, 70)                                              AS template
FROM shares sh JOIN templates tp USING (template_id)
WHERE sh.share_anom > 0
ORDER BY rank, sh.template_id
LIMIT 10;

-- name: longest_silence_inside_session
-- For each session, the longest gap between two consecutive lines, using
-- LAG() over the lines of the block, compared between normal and failed
-- sessions. Runs on a fixed 5% sample of blocks to stay fast.
WITH gaps AS (
    SELECT l.block_id,
           EXTRACT(EPOCH FROM l.ts - LAG(l.ts) OVER (PARTITION BY l.block_id ORDER BY l.line_id)) AS gap_s
    FROM lines l
    WHERE l.block_id IN (SELECT block_id FROM sessions TABLESAMPLE SYSTEM (5) REPEATABLE (7))
),
per_block AS (
    SELECT block_id, max(gap_s) AS max_gap_s FROM gaps GROUP BY block_id
)
SELECT CASE WHEN s.is_anomaly THEN 'Anomaly' ELSE 'Normal' END     AS label,
       count(*)                                                     AS sampled_sessions,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY p.max_gap_s)     AS median_max_gap_s,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY p.max_gap_s)     AS p90_max_gap_s
FROM per_block p JOIN sessions s USING (block_id)
GROUP BY s.is_anomaly
ORDER BY label;

-- name: failures_over_time
-- Sessions and failures per hour of the 38.7-hour log, with a running total
-- (SUM() OVER). This is why the chronological split matters: the failure rate
-- is not flat over time.
WITH hourly AS (
    SELECT date_trunc('hour', first_ts)        AS hour,
           count(*)                            AS sessions,
           count(*) FILTER (WHERE is_anomaly)  AS failed
    FROM sessions
    GROUP BY 1
)
SELECT hour,
       sessions,
       failed,
       round(100.0 * failed / sessions, 2)                              AS failed_pct,
       SUM(sessions) OVER (ORDER BY hour)                               AS sessions_so_far,
       round(100.0 * SUM(sessions) OVER (ORDER BY hour) / SUM(sessions) OVER (), 1) AS pct_of_all_so_far
FROM hourly
ORDER BY hour;

-- name: evidence_lines_for_session
-- The lookup the checker runs: every line of one block in order, with its
-- position inside the session (ROW_NUMBER) and seconds since the first line.
-- The block below is the first failed session in the log.
SELECT ROW_NUMBER() OVER w                                       AS pos,
       l.line_id,
       l.ts,
       EXTRACT(EPOCH FROM l.ts - FIRST_VALUE(l.ts) OVER w)       AS seconds_in,
       l.level,
       left(l.content, 90)                                       AS content
FROM lines l
WHERE l.block_id = (SELECT block_id FROM sessions WHERE is_anomaly ORDER BY first_line_id LIMIT 1)
WINDOW w AS (ORDER BY l.line_id)
ORDER BY l.line_id;
