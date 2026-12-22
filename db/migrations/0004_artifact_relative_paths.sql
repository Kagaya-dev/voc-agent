-- 产物路径统一成"相对文件名"，不写绝对路径。
--
-- 为什么：绝对路径一旦进库，就是机器/容器强耦合。
-- 我在 docker 里跑过一次 worker，库里留下了 4 条 `/app/reports/...` 的产物行——
-- 宿主机上根本不存在这些文件，审计直接"账实不符"。换成相对名后，
-- 路径 = 报告目录 + 名字，换机器/换容器/换环境都成立。

UPDATE artifacts SET path = regexp_replace(path, '^.*[/\\]', '');

-- 归一后可能出现重复行（同一个文件之前被登记了两次），保留最新一行
DELETE FROM artifacts a
USING artifacts b
WHERE a.run_id IS NOT NULL
  AND a.run_id = b.run_id
  AND a.kind = b.kind
  AND a.path = b.path
  AND a.id < b.id;

-- 从"靠代码记得去重"变成"数据库不允许重复"
CREATE UNIQUE INDEX IF NOT EXISTS artifacts_run_kind_path
    ON artifacts (run_id, kind, path) WHERE run_id IS NOT NULL;
