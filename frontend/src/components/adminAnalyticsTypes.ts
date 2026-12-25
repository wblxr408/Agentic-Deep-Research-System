export type Counts=Record<string,number>
export interface Latency {n:number;missing:number;p50_ms:number|null;p95_ms:number|null;p99_ms:number|null}
export interface Group {name:string;calls:number;success:number;closed_calls:number;success_rate:number|null;tokens:number;known_cost_usd:number;unknown_cost_calls:number;latency:Latency}
export interface Task {id:string;owner_id:string;username:string;status:string;created_at:string;updated_at:string;completed_at:string|null;execution_id:string|null;runtime_status:string;checkpoint_seq:number;used_tokens:number;unlimited?:boolean;max_tokens:number|null;used_tools:number;elapsed_seconds:number;stale_seconds:number;stop_reason:string|null;current_stage:string;audit_status:string;reader_status:string;surface_status:string;required_claims:number;supported_claims:number;exempt_claims:number;audit_contract:string|null;revision_events:number;replan_events:number;evidence_events:number;recovery_events:number;structure_retry_events:number;method_selected:number;method_sent:number;template_id:string|null}
export interface TaskPage {items:Task[];total:number;limit:number;offset:number}
export interface TaskDetail {task:Task;loops:Array<{id:string;at:string|null;stage:string;event_type:string;status:string|null;attempt:string|null;kind:string}>;report_versions:Array<{sequence:number;status:string;created_at:string}>;history_limit:number}
export interface Analytics {
 schema_version:string;generated_at:string;window:{start:string;end:string;timezone:string};
 overview:{tasks:number;completed:number;running:number;paused:number;failed:number;canceled:number;completion_rate:number|null;users:number;new_users:number;research_active_users:number;used_tokens:number;token_allowance:number|null;unlimited_tasks?:number;tool_requests:number;elapsed_seconds:number;stalled_tasks:number};
 statuses:Counts;stages:Counts;stop_reasons:Counts;
 usage:{model_calls:number;tool_calls:number;settled_tokens:number;provider_reported_tokens:number;estimated_calls:number;reserved_tokens:number;inflight_calls:number;known_cost_usd:number;unknown_cost_calls:number;costed_calls:number;observed_closed_calls:number;model_latency:Latency;tool_latency:Latency;cache_read_tokens:number;cache_write_tokens:number;cache_observed_calls:number};
 models:Group[];providers:Group[];model_stages:Group[];tools:Group[];model_statuses:Counts;tool_errors:Counts;
 quality:{audit:Counts;reader:Counts;surface:Counts;required_claims:number;supported_claims:number;exempt_claims:number;audited_tasks:number;repeated_revision_tasks:number;revision_events:number;replan_events:number;evidence_events:number;recovery_events:number;structure_retry_events:number;first_pass_rate:number|null;new_issue_count:number|null;resolved_issue_count:number|null;contracts:Counts;support_rate:number|null};
 users:Array<{id:string;username:string;role:string;is_active:boolean;created_at:string;tasks:number;completed:number;used_tokens:number;model_calls:number;research_active:boolean}>;
 trend:Array<{date:string;tasks:number;completed:number;tokens:number;model_calls:number;tool_calls:number;known_cost_usd:number}>;
 documents:{total:number;statuses:Counts;types:Counts;chunks:number;referenced:number;processing:Array<{kind:string;status:string;count:number;accepted:number;usage_recorded:number}>;sync:Array<{status:string;count:number}>};
 methods:{skills:number;enabled_skills:number;templates:number;template_versions:number;selected_tasks:number;sent_tasks:number;template_tasks:number;stages:Array<{stage:string;usage:string;count:number}>};
 coverage:{model_receipts:number;tool_receipts:number;cost_known_rate:number|null;audit_coverage_rate:number|null;receipt_time_semantics:string;task_time_semantics:string;issue_change_history:string;online_users:string};
 filters:{owners:Array<{id:string;username:string}>;models:string[];stages:string[]};selection:{owner_id:string|null;model:string|null;stage:string|null}
}
