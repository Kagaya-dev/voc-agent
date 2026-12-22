-- 0003_auth_tenant.sql · 账号、租户隔离（RLS）、最小权限角色
--
-- 设计要点（面试讲这三条）：
--   1. 应用连库用 **voc_app**（非属主、不能 BYPASSRLS），属主 voc 只做迁移；
--      属主默认**绕过** RLS，只建策略不改角色 = 隔离根本没生效（这是最常见的假安全）。
--   2. 策略用 `current_setting('app.tenant_id', true)`：**没设就是 NULL，一行都读不到**（fail-closed），
--      忘记加 WHERE 也不会串租户。
--   3. 租户上下文由连接参数带进去（`options=-c app.tenant_id=...`），
--      一个租户一个连接池——不会出现"同一连接上一个请求的租户串到下一个请求"。

-- ---------------------------------------------------------------- 账号
CREATE TABLE IF NOT EXISTS users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     text NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    email         text NOT NULL,
    password_hash text NOT NULL,
    role          text NOT NULL DEFAULT 'operator'
                  CHECK (role IN ('owner', 'operator', 'viewer')),
    is_active     boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_login_at timestamptz
);
-- 邮箱只在租户内唯一（不同公司可以有同一个邮箱）
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_tenant_email ON users (tenant_id, lower(email));

-- ---------------------------------------------------------------- 外键（幂等）
-- 先给历史数据补齐租户行：老数据里有 tenant_id='bench' 这类只存在于作业表的值，
-- 直接加外键会失败。迁移要能"带着存量数据上线"，不能要求先清库。
INSERT INTO tenants (id, name, plan)
SELECT DISTINCT tenant_id, '历史租户：' || tenant_id, 'standard'
FROM (SELECT tenant_id FROM runs UNION SELECT tenant_id FROM jobs) t
WHERE tenant_id IS NOT NULL
ON CONFLICT (id) DO NOTHING;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'runs_tenant_fk') THEN
        ALTER TABLE runs ADD CONSTRAINT runs_tenant_fk
            FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'jobs_tenant_fk') THEN
        ALTER TABLE jobs ADD CONSTRAINT jobs_tenant_fk
            FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT;
    END IF;
END $$;

-- ---------------------------------------------------------------- 最小权限角色
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voc_app') THEN
        -- 不 SUPERUSER、不 BYPASSRLS、不继承：RLS 对它生效
        CREATE ROLE voc_app LOGIN PASSWORD 'voc_app' NOSUPERUSER NOBYPASSRLS NOINHERIT;
    END IF;
END $$;

GRANT CONNECT ON DATABASE voc TO voc_app;
GRANT USAGE ON SCHEMA public TO voc_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO voc_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO voc_app;
-- 以后新建的表自动授权（否则每次加表都要记得 GRANT，漏一次就 500）
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO voc_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO voc_app;

-- ---------------------------------------------------------------- RLS
-- 租户主表 + 直接带 tenant_id 的表：一条策略即可
ALTER TABLE runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS p_runs_tenant ON runs;
CREATE POLICY p_runs_tenant ON runs
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS p_jobs_tenant ON jobs;
CREATE POLICY p_jobs_tenant ON jobs
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

-- 子表没有 tenant_id：用 EXISTS 回指父表（写时同样校验，防止把内容写进别人的 run）
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['run_steps', 'findings', 'actions', 'artifacts', 'observations']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', 'p_' || t || '_tenant', t);
        EXECUTE format($f$
            CREATE POLICY %I ON %I
                USING (EXISTS (SELECT 1 FROM runs r
                               WHERE r.id = %I.run_id
                                 AND r.tenant_id = current_setting('app.tenant_id', true)))
                WITH CHECK (EXISTS (SELECT 1 FROM runs r
                               WHERE r.id = %I.run_id
                                 AND r.tenant_id = current_setting('app.tenant_id', true)))
        $f$, 'p_' || t || '_tenant', t, t, t);
    END LOOP;
END $$;

-- 知识库检索留痕：只按 run 归属校验；手工灌数据（kb_seed）走属主，不受影响
ALTER TABLE kb_retrievals ENABLE ROW LEVEL SECURITY;
ALTER TABLE kb_retrievals FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS p_kb_ret_tenant ON kb_retrievals;
CREATE POLICY p_kb_ret_tenant ON kb_retrievals
    USING (EXISTS (SELECT 1 FROM runs r
                   WHERE r.id = kb_retrievals.run_id
                     AND r.tenant_id = current_setting('app.tenant_id', true)))
    WITH CHECK (EXISTS (SELECT 1 FROM runs r
                   WHERE r.id = kb_retrievals.run_id
                     AND r.tenant_id = current_setting('app.tenant_id', true)));

-- 审计日志：只允许读本租户实体（run/job 的 id 前缀）；写入不拦（审计必须能写进去）
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS p_audit_tenant ON audit_log;
CREATE POLICY p_audit_tenant ON audit_log
    USING (EXISTS (SELECT 1 FROM runs r
                   WHERE r.tenant_id = current_setting('app.tenant_id', true)
                     AND (audit_log.entity_id = r.id::text
                          OR audit_log.entity_id LIKE r.id::text || ':%')));

-- ⚠️ 视图是 RLS 的经典洞：PG15+ 之前视图默认以**属主**权限执行，
-- 而属主（voc）会绕过 RLS —— 直接 SELECT 视图就能看见所有租户。
-- 这里显式改成 security_invoker，让视图按**调用者**权限跑策略。
ALTER VIEW v_run_summary SET (security_invoker = true);
ALTER VIEW v_queue_health SET (security_invoker = true);
ALTER VIEW v_tenant_usage SET (security_invoker = true);

-- ---------------------------------------------------------------- 演示租户与账号
-- 两个租户各一个 owner：用来演示"A 看不见 B"（密码 demo1234）。
-- 租户行必须先有：空库上 runs/jobs 都是空的，上面的回填插不出 'demo'/'acme'，
-- 直接插 users 会撞 FK（我在 CI 空库上踩过：migration 整体回滚，于是所有表都没授权）。
INSERT INTO tenants (id, name, plan) VALUES
    ('demo', '演示租户', 'standard'),
    ('acme', '对照租户', 'standard')
ON CONFLICT (id) DO NOTHING;

INSERT INTO users (tenant_id, email, password_hash, role)
VALUES
    ('demo', 'demo@voc.local', 'scrypt$16384$8$1$dm9jLWRlbW8tc2FsdC0wMQ==$JAannsCrPJlJAy21tQZcq3sVPKvaX/vXp7xyF+gwZ8A=', 'owner'),
    ('acme', 'acme@voc.local', 'scrypt$16384$8$1$dm9jLWFjbWUtc2FsdC0wMQ==$5q2/BuhzCHk4vIr+rcO83GMxJGpT8c8d44nTOYz53ZI=', 'owner')
ON CONFLICT (tenant_id, lower(email)) DO NOTHING;
