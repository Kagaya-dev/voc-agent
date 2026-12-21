"""第一份业务数字：评论规模、星级分布、差评率、评论最多的 ASIN。"""

import argparse

import duckdb


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default="data/mini.parquet")
    args = ap.parse_args()

    con = duckdb.connect()
    con.execute(f"CREATE VIEW r AS SELECT * FROM read_parquet('{args.parquet}')")

    print("== 总量 ==")
    print(con.sql("""
        SELECT count(*) AS 评论数,
               count(DISTINCT parent_asin) AS 商品数,
               count(DISTINCT asin) AS 变体数
        FROM r
    """).df().to_string(index=False))

    print("\n== 星级分布 ==")
    print(con.sql("""
        SELECT rating AS 星级,
               count(*) AS 条数,
               round(100.0 * count(*) / sum(count(*)) OVER (), 2) AS 占比
        FROM r GROUP BY 1 ORDER BY 1
    """).df().to_string(index=False))

    print("\n== 差评率（1~2 星） ==")
    print(con.sql("""
        SELECT round(100.0 * avg(CASE WHEN rating <= 2 THEN 1 ELSE 0 END), 2) AS 差评率
        FROM r
    """).df().to_string(index=False))

    print("\n== 评论最多的 10 个商品（parent_asin） ==")
    print(con.sql("""
        SELECT parent_asin,
               count(*) AS 评论数,
               round(avg(rating), 2) AS 平均分,
               round(100.0 * avg(CASE WHEN rating <= 2 THEN 1 ELSE 0 END), 2) AS 差评率
        FROM r GROUP BY 1 ORDER BY 评论数 DESC LIMIT 10
    """).df().to_string(index=False))


if __name__ == "__main__":
    main()