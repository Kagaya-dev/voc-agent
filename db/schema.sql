-- 基线结构：表 / 视图 / 索引 / RLS 开关。只在【空库】上执行（见 src/voc_agent/pg.py 的 migrate）。
-- 生成方式：pg_dump --schema-only --no-owner --no-privileges，再去掉 CREATE POLICY（策略归 0003 管），
-- 并去掉 set_config('search_path') —— pg_dump 会把 search_path 清空，后续未限定名的语句就找不到表了。
-- 也排除了 schema_migrations 与 LangGraph 的 checkpoint 表：它们由运行时自建。

--
-- PostgreSQL database dump
--


-- Dumped from database version 16.16 (Debian 16.16-1.pgdg13+1)
-- Dumped by pg_dump version 16.16 (Debian 16.16-1.pgdg13+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: assert_decided_by(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.assert_decided_by() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status IN ('approved','rejected') AND NEW.decided_by IS NULL THEN
        RAISE EXCEPTION '审批动作必须记录 decided_by';
    END IF;
    RETURN NEW;
END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: actions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.actions (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    code text NOT NULL,
    root_cause text NOT NULL,
    why text NOT NULL,
    steps jsonb DEFAULT '[]'::jsonb NOT NULL,
    acceptance text NOT NULL,
    effort text,
    risk text,
    needs_human boolean DEFAULT false NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL,
    decided_by text,
    decided_at timestamp with time zone,
    decided_note text,
    citations jsonb DEFAULT '[]'::jsonb NOT NULL
);

ALTER TABLE ONLY public.actions FORCE ROW LEVEL SECURITY;


--
-- Name: actions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.actions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: actions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.actions_id_seq OWNED BY public.actions.id;


--
-- Name: artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.artifacts (
    id bigint NOT NULL,
    run_id uuid,
    asin text NOT NULL,
    kind text NOT NULL,
    path text NOT NULL,
    sha256 text NOT NULL,
    bytes integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.artifacts FORCE ROW LEVEL SECURITY;


--
-- Name: artifacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.artifacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: artifacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.artifacts_id_seq OWNED BY public.artifacts.id;


--
-- Name: asins; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.asins (
    parent_asin text NOT NULL,
    title text,
    category text,
    brand text,
    review_count integer DEFAULT 0 NOT NULL,
    neg_count integer DEFAULT 0 NOT NULL,
    first_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    last_run_at timestamp with time zone
);


--
-- Name: audit_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_log (
    id bigint NOT NULL,
    actor text DEFAULT 'local'::text NOT NULL,
    action text NOT NULL,
    entity text NOT NULL,
    entity_id text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.audit_log FORCE ROW LEVEL SECURITY;


--
-- Name: audit_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: audit_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.audit_log_id_seq OWNED BY public.audit_log.id;


--
-- Name: eval_labels; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.eval_labels (
    id bigint NOT NULL,
    dataset text NOT NULL,
    review_key text NOT NULL,
    aspect text NOT NULL,
    is_product_issue boolean DEFAULT true NOT NULL,
    annotator text DEFAULT 'human'::text NOT NULL,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: eval_labels_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.eval_labels_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: eval_labels_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.eval_labels_id_seq OWNED BY public.eval_labels.id;


--
-- Name: eval_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.eval_runs (
    id bigint NOT NULL,
    dataset text NOT NULL,
    model text NOT NULL,
    prompt_version text NOT NULL,
    n integer NOT NULL,
    top1_acc numeric(5,2),
    micro_f1 numeric(5,2),
    evidence_hit numeric(5,2),
    metrics jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: eval_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.eval_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: eval_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.eval_runs_id_seq OWNED BY public.eval_runs.id;


--
-- Name: findings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.findings (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    node text NOT NULL,
    tool text,
    ok boolean DEFAULT true NOT NULL,
    error text,
    data jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.findings FORCE ROW LEVEL SECURITY;


--
-- Name: findings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.findings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: findings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.findings_id_seq OWNED BY public.findings.id;


--
-- Name: jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.jobs (
    id text NOT NULL,
    kind text NOT NULL,
    status text DEFAULT 'queued'::text NOT NULL,
    progress integer DEFAULT 0 NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    result jsonb,
    error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tenant_id text DEFAULT 'demo'::text NOT NULL,
    priority integer DEFAULT 0 NOT NULL,
    worker_id text,
    lease_expires_at timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone
);

ALTER TABLE ONLY public.jobs FORCE ROW LEVEL SECURITY;


--
-- Name: kb_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.kb_cards (
    id text NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    aspect text,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    source text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: kb_retrievals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.kb_retrievals (
    id bigint NOT NULL,
    run_id uuid,
    query text NOT NULL,
    aspect text,
    hits jsonb DEFAULT '[]'::jsonb NOT NULL,
    latency_ms integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.kb_retrievals FORCE ROW LEVEL SECURITY;


--
-- Name: kb_retrievals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.kb_retrievals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: kb_retrievals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.kb_retrievals_id_seq OWNED BY public.kb_retrievals.id;


--
-- Name: observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.observations (
    id bigint NOT NULL,
    asin text NOT NULL,
    run_id uuid,
    root_cause text NOT NULL,
    mode text NOT NULL,
    recent_rate numeric(6,4),
    prior_rate numeric(6,4),
    delta_pct numeric(6,2),
    small_sample boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.observations FORCE ROW LEVEL SECURITY;


--
-- Name: observations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.observations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: observations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.observations_id_seq OWNED BY public.observations.id;


--
-- Name: run_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.run_steps (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    seq integer NOT NULL,
    node text NOT NULL,
    title text NOT NULL,
    status text DEFAULT 'ok'::text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

ALTER TABLE ONLY public.run_steps FORCE ROW LEVEL SECURITY;


--
-- Name: run_steps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.run_steps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: run_steps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.run_steps_id_seq OWNED BY public.run_steps.id;


--
-- Name: runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    asin text NOT NULL,
    thread_id text NOT NULL,
    status text DEFAULT 'queued'::text NOT NULL,
    limit_n integer DEFAULT 120 NOT NULL,
    months integer DEFAULT 24 NOT NULL,
    hops integer DEFAULT 0 NOT NULL,
    tokens_prompt integer DEFAULT 0 NOT NULL,
    tokens_completion integer DEFAULT 0 NOT NULL,
    analyzed_count integer DEFAULT 0 NOT NULL,
    pain_count integer DEFAULT 0 NOT NULL,
    evidence_hit_pct numeric(5,2),
    error text,
    created_by text DEFAULT 'local'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    started_at timestamp with time zone,
    tenant_id text DEFAULT 'demo'::text NOT NULL
);

ALTER TABLE ONLY public.runs FORCE ROW LEVEL SECURITY;


--
-- Name: tenants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.tenants (
    id text NOT NULL,
    name text NOT NULL,
    plan text DEFAULT 'standard'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    tenant_id text NOT NULL,
    email text NOT NULL,
    password_hash text NOT NULL,
    role text DEFAULT 'operator'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_login_at timestamp with time zone,
    CONSTRAINT users_role_check CHECK ((role = ANY (ARRAY['owner'::text, 'operator'::text, 'viewer'::text])))
);


--
-- Name: v_queue_health; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_queue_health WITH (security_invoker='true') AS
 SELECT count(*) FILTER (WHERE (status = 'queued'::text)) AS queued,
    count(*) FILTER (WHERE (status = 'running'::text)) AS running,
    count(*) FILTER (WHERE (status = 'failed'::text)) AS failed,
    count(*) FILTER (WHERE (status = 'done'::text)) AS done,
    percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY ((EXTRACT(epoch FROM (started_at - created_at)))::double precision)) FILTER (WHERE (status = ANY (ARRAY['running'::text, 'done'::text]))) AS p50_wait_s,
    percentile_cont((0.95)::double precision) WITHIN GROUP (ORDER BY ((EXTRACT(epoch FROM (started_at - created_at)))::double precision)) FILTER (WHERE (status = ANY (ARRAY['running'::text, 'done'::text]))) AS p95_wait_s,
    percentile_cont((0.5)::double precision) WITHIN GROUP (ORDER BY ((EXTRACT(epoch FROM (finished_at - started_at)))::double precision)) FILTER (WHERE (status = 'done'::text)) AS p50_run_s,
    percentile_cont((0.95)::double precision) WITHIN GROUP (ORDER BY ((EXTRACT(epoch FROM (finished_at - started_at)))::double precision)) FILTER (WHERE (status = 'done'::text)) AS p95_run_s
   FROM public.jobs;


--
-- Name: v_run_summary; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_run_summary WITH (security_invoker='true') AS
 SELECT r.id,
    r.asin,
    a.title,
    r.status,
    r.hops,
    r.tenant_id,
    (r.tokens_prompt + r.tokens_completion) AS tokens,
    r.analyzed_count,
    r.pain_count,
    r.evidence_hit_pct,
    ( SELECT count(*) AS count
           FROM public.actions ac
          WHERE ((ac.run_id = r.id) AND (ac.status = 'approved'::text))) AS approved_n,
    ( SELECT count(*) AS count
           FROM public.actions ac
          WHERE (ac.run_id = r.id)) AS actions_n,
    ( SELECT count(*) AS count
           FROM public.observations ob
          WHERE (ob.run_id = r.id)) AS observations_n,
    r.created_at,
    r.started_at,
    r.finished_at,
    r.error
   FROM (public.runs r
     JOIN public.asins a ON ((a.parent_asin = r.asin)));


--
-- Name: v_tenant_usage; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.v_tenant_usage WITH (security_invoker='true') AS
 SELECT tenant_id,
    count(*) AS runs,
    COALESCE(sum((tokens_prompt + tokens_completion)), (0)::bigint) AS tokens,
    COALESCE(sum(analyzed_count), (0)::bigint) AS reviews_analyzed,
    COALESCE(round(avg(evidence_hit_pct), 1), (0)::numeric) AS avg_evidence_hit
   FROM public.runs
  GROUP BY tenant_id;


--
-- Name: actions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.actions ALTER COLUMN id SET DEFAULT nextval('public.actions_id_seq'::regclass);


--
-- Name: artifacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts ALTER COLUMN id SET DEFAULT nextval('public.artifacts_id_seq'::regclass);


--
-- Name: audit_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log ALTER COLUMN id SET DEFAULT nextval('public.audit_log_id_seq'::regclass);


--
-- Name: eval_labels id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.eval_labels ALTER COLUMN id SET DEFAULT nextval('public.eval_labels_id_seq'::regclass);


--
-- Name: eval_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.eval_runs ALTER COLUMN id SET DEFAULT nextval('public.eval_runs_id_seq'::regclass);


--
-- Name: findings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.findings ALTER COLUMN id SET DEFAULT nextval('public.findings_id_seq'::regclass);


--
-- Name: kb_retrievals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.kb_retrievals ALTER COLUMN id SET DEFAULT nextval('public.kb_retrievals_id_seq'::regclass);


--
-- Name: observations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observations ALTER COLUMN id SET DEFAULT nextval('public.observations_id_seq'::regclass);


--
-- Name: run_steps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.run_steps ALTER COLUMN id SET DEFAULT nextval('public.run_steps_id_seq'::regclass);


--
-- Name: actions actions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.actions
    ADD CONSTRAINT actions_pkey PRIMARY KEY (id);


--
-- Name: actions actions_run_id_code_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.actions
    ADD CONSTRAINT actions_run_id_code_key UNIQUE (run_id, code);


--
-- Name: artifacts artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT artifacts_pkey PRIMARY KEY (id);


--
-- Name: asins asins_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.asins
    ADD CONSTRAINT asins_pkey PRIMARY KEY (parent_asin);


--
-- Name: audit_log audit_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);


--
-- Name: eval_labels eval_labels_dataset_review_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.eval_labels
    ADD CONSTRAINT eval_labels_dataset_review_key_key UNIQUE (dataset, review_key);


--
-- Name: eval_labels eval_labels_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.eval_labels
    ADD CONSTRAINT eval_labels_pkey PRIMARY KEY (id);


--
-- Name: eval_runs eval_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.eval_runs
    ADD CONSTRAINT eval_runs_pkey PRIMARY KEY (id);


--
-- Name: findings findings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.findings
    ADD CONSTRAINT findings_pkey PRIMARY KEY (id);


--
-- Name: jobs jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_pkey PRIMARY KEY (id);


--
-- Name: kb_cards kb_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.kb_cards
    ADD CONSTRAINT kb_cards_pkey PRIMARY KEY (id);


--
-- Name: kb_retrievals kb_retrievals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.kb_retrievals
    ADD CONSTRAINT kb_retrievals_pkey PRIMARY KEY (id);


--
-- Name: observations observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observations
    ADD CONSTRAINT observations_pkey PRIMARY KEY (id);


--
-- Name: run_steps run_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_pkey PRIMARY KEY (id);


--
-- Name: run_steps run_steps_run_id_seq_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_run_id_seq_key UNIQUE (run_id, seq);


--
-- Name: runs runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.runs
    ADD CONSTRAINT runs_pkey PRIMARY KEY (id);


--
-- Name: tenants tenants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.tenants
    ADD CONSTRAINT tenants_pkey PRIMARY KEY (id);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: artifacts_run_kind_path; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX artifacts_run_kind_path ON public.artifacts USING btree (run_id, kind, path) WHERE (run_id IS NOT NULL);


--
-- Name: ix_actions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_actions_status ON public.actions USING btree (status);


--
-- Name: ix_audit_entity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_entity ON public.audit_log USING btree (entity, entity_id);


--
-- Name: ix_eval_runs_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_eval_runs_time ON public.eval_runs USING btree (dataset, created_at DESC);


--
-- Name: ix_jobs_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_jobs_claim ON public.jobs USING btree (priority DESC, created_at) WHERE (status = 'queued'::text);


--
-- Name: ix_jobs_lease; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_jobs_lease ON public.jobs USING btree (lease_expires_at) WHERE (status = 'running'::text);


--
-- Name: ix_kb_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_kb_kind ON public.kb_cards USING btree (kind, aspect);


--
-- Name: ix_runs_asin_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_runs_asin_time ON public.runs USING btree (asin, created_at DESC);


--
-- Name: ix_runs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_runs_status ON public.runs USING btree (status);


--
-- Name: ix_runs_tenant_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_runs_tenant_time ON public.runs USING btree (tenant_id, created_at DESC);


--
-- Name: ux_runs_active_asin; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ux_runs_active_asin ON public.runs USING btree (asin) WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]));


--
-- Name: ux_users_tenant_email; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ux_users_tenant_email ON public.users USING btree (tenant_id, lower(email));


--
-- Name: actions trg_actions_decided_by; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_actions_decided_by BEFORE INSERT OR UPDATE ON public.actions FOR EACH ROW EXECUTE FUNCTION public.assert_decided_by();


--
-- Name: actions actions_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.actions
    ADD CONSTRAINT actions_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE CASCADE;


--
-- Name: artifacts artifacts_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT artifacts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE CASCADE;


--
-- Name: findings findings_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.findings
    ADD CONSTRAINT findings_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE CASCADE;


--
-- Name: jobs jobs_tenant_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_tenant_fk FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;


--
-- Name: kb_retrievals kb_retrievals_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.kb_retrievals
    ADD CONSTRAINT kb_retrievals_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE CASCADE;


--
-- Name: observations observations_asin_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observations
    ADD CONSTRAINT observations_asin_fkey FOREIGN KEY (asin) REFERENCES public.asins(parent_asin) ON DELETE CASCADE;


--
-- Name: observations observations_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observations
    ADD CONSTRAINT observations_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE SET NULL;


--
-- Name: run_steps run_steps_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.run_steps
    ADD CONSTRAINT run_steps_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.runs(id) ON DELETE CASCADE;


--
-- Name: runs runs_asin_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.runs
    ADD CONSTRAINT runs_asin_fkey FOREIGN KEY (asin) REFERENCES public.asins(parent_asin) ON DELETE CASCADE;


--
-- Name: runs runs_tenant_fk; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.runs
    ADD CONSTRAINT runs_tenant_fk FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT;


--
-- Name: users users_tenant_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE;


--
-- Name: actions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.actions ENABLE ROW LEVEL SECURITY;

--
-- Name: artifacts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.artifacts ENABLE ROW LEVEL SECURITY;

--
-- Name: audit_log; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.audit_log ENABLE ROW LEVEL SECURITY;

--
-- Name: findings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.findings ENABLE ROW LEVEL SECURITY;

--
-- Name: jobs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;

--
-- Name: kb_retrievals; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.kb_retrievals ENABLE ROW LEVEL SECURITY;

--
-- Name: observations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.observations ENABLE ROW LEVEL SECURITY;

--
-- Name: actions p_actions_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_actions_tenant ON public.actions USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = actions.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = actions.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: artifacts p_artifacts_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_artifacts_tenant ON public.artifacts USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = artifacts.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = artifacts.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: audit_log p_audit_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_audit_tenant ON public.audit_log USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.tenant_id = current_setting('app.tenant_id'::text, true)) AND ((audit_log.entity_id = (r.id)::text) OR (audit_log.entity_id ~~ ((r.id)::text || ':%'::text)))))));


--
-- Name: findings p_findings_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_findings_tenant ON public.findings USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = findings.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = findings.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: jobs p_jobs_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_jobs_tenant ON public.jobs USING ((tenant_id = current_setting('app.tenant_id'::text, true))) WITH CHECK ((tenant_id = current_setting('app.tenant_id'::text, true)));


--
-- Name: kb_retrievals p_kb_ret_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_kb_ret_tenant ON public.kb_retrievals USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = kb_retrievals.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = kb_retrievals.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: observations p_observations_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_observations_tenant ON public.observations USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = observations.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = observations.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: run_steps p_run_steps_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_run_steps_tenant ON public.run_steps USING ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = run_steps.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true)))))) WITH CHECK ((EXISTS ( SELECT 1
   FROM public.runs r
  WHERE ((r.id = run_steps.run_id) AND (r.tenant_id = current_setting('app.tenant_id'::text, true))))));


--
-- Name: runs p_runs_tenant; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY p_runs_tenant ON public.runs USING ((tenant_id = current_setting('app.tenant_id'::text, true))) WITH CHECK ((tenant_id = current_setting('app.tenant_id'::text, true)));


--
-- Name: run_steps; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.run_steps ENABLE ROW LEVEL SECURITY;

--
-- Name: runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.runs ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--


