-- 依据落库：知识卡的引用从"内存里看得见"变成"库里查得到"
-- 之前 cites 只写在 why 文本里，前端 actions 拿不到 citations 字段
ALTER TABLE actions ADD COLUMN IF NOT EXISTS citations jsonb NOT NULL DEFAULT '[]'::jsonb;
