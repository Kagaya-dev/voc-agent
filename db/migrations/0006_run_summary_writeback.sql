-- 让列表接口能直接看到写回状态：视图要重建（CREATE OR REPLACE 保留 security_invoker）。
CREATE OR REPLACE VIEW public.v_run_summary WITH (security_invoker='true') AS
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
    r.error,
    r.writeback_status,
    ( SELECT count(*) AS count
           FROM public.writebacks w
          WHERE (w.run_id = r.id)) AS writebacks_n
   FROM (public.runs r
     JOIN public.asins a ON ((a.parent_asin = r.asin)));

GRANT SELECT ON public.v_run_summary TO voc_app;
