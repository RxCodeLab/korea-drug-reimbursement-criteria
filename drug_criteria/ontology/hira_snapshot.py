from pathlib import Path

BOARD = "https://www.hira.or.kr/bbsDummyKR.do?pgmid=HIRAA030014050000&brdScnBltNo=4&brdBltNo="


def snapshot(database: Path, as_of: str, output: Path, spill: Path, *, since: str | None = None):
    import duckdb

    with duckdb.connect(str(database), read_only=True, config={"temp_directory": str(spill), "threads": 2, "memory_limit": "4GB"}) as db:
        db.execute("""
            COPY (
                WITH available AS (
                    SELECT post_id, list_date FROM posts
                    WHERE kind = 'drug list' AND list_date <= CAST($as_of AS DATE)
                      AND EXISTS (SELECT 1 FROM drug_list d WHERE d.post_id = posts.post_id)
                    QUALIFY row_number() OVER (PARTITION BY list_date ORDER BY post_id DESC) = 1
                ), chosen AS (
                    SELECT post_id, list_date FROM available
                    WHERE ($since IS NOT NULL AND list_date >= CAST($since AS DATE))
                       OR list_date = (SELECT max(list_date) FROM available
                                       WHERE $since IS NULL OR list_date < CAST($since AS DATE))
                )
                SELECT d.gen_code AS ingredient_code, d.product_code,
                       coalesce(d.gen_name, '') AS ingredient_name,
                       coalesce(d.route, '') AS route, coalesce(d.product_name, '') AS product_name,
                       d.file, concat_ws('/', nullif(d.member,''), d.sheet, d.row_no) AS locator,
                       $board || d.post_id AS url, strftime(d.list_date, '%Y%m%d') AS release,
                       f.sha256
                FROM chosen c JOIN drug_list d ON c.post_id = d.post_id
                JOIN files f ON f.post_id = d.post_id AND f.file = d.file
                    AND coalesce(f.member, '') = coalesce(d.member, '')
                WHERE d.gen_code IS NOT NULL AND d.product_code IS NOT NULL
                ORDER BY c.list_date, d.file, d.member, d.sheet, d.row_no
            ) TO $output (FORMAT CSV, HEADER)
        """, {"as_of": as_of, "output": str(output), "board": BOARD, "since": since})
