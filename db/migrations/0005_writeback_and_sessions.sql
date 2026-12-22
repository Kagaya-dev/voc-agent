-- 0005：会话吊销 + 登录锁定 + 写回记录
--
-- 三件事各自解决一个"演示不出来的问题"：
--   1) token_version：JWT 是无状态的，停用账号之外还得能"立刻踢掉所有已签发 token"；
--   2) failed_attempts / locked_until：没锁定的话，密码可以被无限猜；
--   3) writebacks：有副作用的动作必须有账本——幂等键、before 快照、回滚，
--      否则"重试一次"就可能把同一个动作写两遍。

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS token_version  integer     NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS failed_attempts integer     NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS locked_until    timestamptz;

CREATE TABLE IF NOT EXISTS writebacks (
    id              bigserial PRIMARY KEY,
    -- 幂等键：同一个 run 的同一动作，重复提交只会有一条记录
    idempotency_key text NOT NULL UNIQUE,
    run_id          uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    action_code     text NOT NULL,
    tenant_id       text NOT NULL,
    adapter         text NOT NULL,
    mode            text NOT NULL,          -- dry_run | apply
    status          text NOT NULL,          -- applied | failed | skipped | rolled_back
    external_id     text,
    request         jsonb,
    result          jsonb,
    before_snapshot jsonb,
    diff_preview    text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS writebacks_run ON writebacks(run_id);

-- 汇总状态落在 run 上，列表页不用 join
ALTER TABLE runs ADD COLUMN IF NOT EXISTS writeback_status text;

ALTER TABLE writebacks ENABLE ROW LEVEL SECURITY;
ALTER TABLE writebacks FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS p_writebacks_tenant ON writebacks;
CREATE POLICY p_writebacks_tenant ON writebacks
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

GRANT SELECT, INSERT, UPDATE, DELETE ON writebacks TO voc_app;
GRANT USAGE, SELECT ON SEQUENCE writebacks_id_seq TO voc_app;
