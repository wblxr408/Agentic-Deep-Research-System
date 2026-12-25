-- 可选。由部署者在需要本地比较时执行。已有配置保留原值。
-- 运行进程使用 ADRS 当前解释器。数据仅限公开任务，工具不进行网络访问。
INSERT INTO mcp_server_registry
    (server_id, transport, endpoint, trust_status, allowed_tools_json, read_only_default,
     secret_policy_json, fingerprint)
VALUES
    ('adrs-metrics', 'stdio', 'app.metrics_mcp', 'trusted', '["compare_rates"]'::jsonb, true,
     '{"transport":{"kind":"stdio","command":"python","args":["-m","app.metrics_mcp"],"timeout_seconds":15},
       "allowed_data_classes":["public"]}'::jsonb, 'adrs-metrics-local-v1')
ON CONFLICT (server_id) DO NOTHING;

-- 需要停用该本地配置时执行下一条语句。
-- UPDATE mcp_server_registry SET trust_status='disabled' WHERE server_id='adrs-metrics' AND fingerprint='adrs-metrics-local-v1';
