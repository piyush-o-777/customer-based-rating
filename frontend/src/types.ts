export type LoadMode = 'constant' | 'ramp_up' | 'spike' | 'hot_agent' | 'duplicate';

export interface LatencySummary {
  count: number;
  avg_ms: number;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  max_ms: number;
}

export interface BottleneckHypothesis {
  constrained_by: string;
  confidence: string;
  evidence: string[];
  explanation: string;
}

export interface AnomalyAlert {
  code: string;
  severity: 'warning' | 'critical';
  component: string;
  message: string;
}

export interface HostTelemetry {
  logical_cpus: number;
  total_memory_mib: number;
  used_memory_mib: number;
  available_memory_mib: number;
  host_cpu_utilization_pct: number;
  host_memory_utilization_pct: number;
  sum_app_cpu_quotas: number;
  sum_app_memory_limits_mib: number;
  remaining_unallocated_cpu_cores: number;
  cpu_overcommitted: boolean;
  memory_overcommitted: boolean;
  overcommit_warnings: string[];
  operating_system: string;
  kernel_version: string;
  docker_version: string;
  cgroup_version: string;
  swap_limit_supported: boolean;
  environment_type: string;
  environment_explanation: string;
}

export interface LoadGeneratorConfig {
  mode: LoadMode;
  target_rps: number;
  max_concurrency: number;
  request_timeout_sec: number;
  duration_sec: number;
  ramp_start_rps: number;
  ramp_step_rps: number;
  ramp_step_interval_sec: number;
  ramp_max_rps: number;
  spike_base_rps: number;
  spike_base_duration_sec: number;
  spike_peak_rps: number;
  spike_peak_duration_sec: number;
  hot_agent_id: number;
  hot_agent_percentage: number;
  duplicate_percentage: number;
  conflict_percentage: number;
  log_sample_rate: number;
}

export interface LoadGeneratorTelemetry {
  status: string;
  target_url: string;
  elapsed_sec: number;
  presets_rps: number[];
  safety_ceilings: {
    max_safe_rps: number;
    max_safe_concurrency: number;
    max_safe_duration_sec: number;
  };
  config: LoadGeneratorConfig;
  configured_target_rps: number;
  actual_dispatched_rps: number;
  completed_rps: number;
  successful_rps: number;
  committed_writes_rps: number;
  failed_rps: number;
  dropped_scheduled_rps: number;
  error_percentage: number;
  total_scheduled: number;
  total_dispatched: number;
  total_completed: number;
  total_successful: number;
  total_committed_writes: number;
  total_idempotent_replays: number;
  total_failed: number;
  total_dropped_scheduled: number;
  total_timeouts: number;
  http_2xx: number;
  http_4xx: number;
  http_5xx: number;
  connection_errors: number;
  in_flight_requests: number;
  queue_depth: number;
  max_concurrency: number;
  connection_pool_utilization_pct: number;
  generator_cpu_pct: number;
  generator_memory_mib: number;
  scheduler_lag_ms: number;
  max_scheduler_lag_ms: number;
  latency: LatencySummary;
  instance_distribution: Record<string, number>;
}

export interface HAProxyServerStats {
  instance_id: string;
  status: string;
  check_status: string;
  current_sessions: number;
  total_requests: number;
  requests_per_sec: number;
  hrsp_2xx: number;
  hrsp_4xx: number;
  hrsp_5xx: number;
  connection_errors: number;
  response_errors: number;
  avg_response_time_ms: number;
  traffic_share_total_pct: number;
  traffic_share_live_pct: number;
}

export interface HAProxyTelemetry {
  available: boolean;
  reason?: string;
  active_backends?: number;
  total_routed_requests?: number;
  frontend?: {
    status: string;
    current_sessions: number;
    total_requests: number;
    requests_per_sec: number;
    hrsp_2xx: number;
    hrsp_4xx: number;
    hrsp_5xx: number;
    request_errors: number;
  };
  servers: Record<string, HAProxyServerStats>;
}

export interface ApiInstanceTelemetry {
  container_id: string;
  container_name: string;
  instance_id: string;
  role: string;
  image: string;
  status: string;
  running: boolean;
  ip_address: string;
  uptime_sec: number;
  restart_count: number;
  exit_code: number;
  oom_killed: boolean;
  restart_policy: string;
  allocated_cpu_cores: number;
  raw_cpu_cores: number;
  raw_cpu_docker_pct: number;
  cpu_quota_utilization_pct: number;
  throttled_periods_total: number;
  throttled_periods_delta: number;
  throttled_time_ms_delta: number;
  allocated_memory_mib: number;
  memory_usage_mib: number;
  memory_utilization_pct: number;
  swap_setting: string;
  network_rx_bytes_per_sec: number;
  network_tx_bytes_per_sec: number;
  env: Record<string, string>;
  live: boolean;
  ready: boolean;
  readiness_detail: string;
  health_status: string;
  haproxy: Partial<HAProxyServerStats>;
  rates: {
    incoming_rps: number;
    completed_rps: number;
    successful_rps: number;
    failed_rps: number;
  };
  app_metrics: {
    worker_count_configured?: number;
    worker_count_reporting?: number;
    draining?: boolean;
    experimental_cpu_burn_ms?: number;
    experimental_cpu_workload_enabled?: boolean;
    active_requests?: number;
    total_incoming?: number;
    total_completed?: number;
    total_success?: number;
    total_created?: number;
    total_idempotent_replays?: number;
    total_conflicts?: number;
    total_failed?: number;
    response_latency?: LatencySummary;
    db_acquire_latency?: LatencySummary;
    db_insert_latency?: LatencySummary;
    db_pool?: {
      ready: boolean;
      per_worker_min: number;
      per_worker_max: number;
      total_pool_min: number;
      total_pool_max: number;
      pool_size: number;
      in_use: number;
      available: number;
      waiting: number;
      acquire_timeout_sec: number;
      statement_timeout_ms: number;
    };
    event_loop_lag_ms?: number;
    max_event_loop_lag_ms?: number;
    configuration?: Record<string, unknown>;
  };
}

export interface DatabaseTelemetry {
  available: boolean;
  status: string;
  reason: string | null;
  sampled_at: string;
  estimated_total_records?: number;
  count_is_estimated?: boolean;
  cumulative_tuple_inserts?: number;
  records_inserted_per_sec?: number;
  exact_unique_request_ids?: number | null;
  last_exact_reconciliation?: {
    exact_total_records: number;
    exact_unique_request_ids: number;
    duplicates_detected: number;
    records_by_instance: Record<string, number>;
    reconciled_at: string;
    query_duration_ms: number;
  } | null;
  storage?: {
    database_size_mib: number;
    ratings_total_relation_mib: number;
    ratings_table_heap_mib: number;
    ratings_indexes_mib: number;
    disk_growth_mib_per_sec: number;
    storage_warning: string | null;
  };
  connections?: {
    active: number;
    idle: number;
    idle_in_transaction: number;
    max_connections: number;
    waiting_queries: number;
    lock_waits: number;
  };
  transactions?: {
    commits_total: number;
    rollbacks_total: number;
    commits_per_sec: number;
    rollbacks_per_sec: number;
    deadlocks: number;
  };
  latencies?: {
    avg_insert_latency_ms: number | null;
    avg_connection_acquire_latency_ms: number | null;
  };
  container: {
    running: boolean;
    status?: string;
    memory_usage_mib: number | null;
    memory_limit_mib: number | null;
    memory_utilization_pct: number | null;
    cpu_quota_utilization_pct: number | null;
    raw_cpu_cores: number | null;
    allocated_cpu_cores: number | null;
  };
}

export interface LogEntry {
  id: string;
  timestamp: string;
  source: string;
  instance_id: string;
  request_id: string | null;
  event_type: string;
  http_method: string | null;
  http_status: number | null;
  processing_duration_ms: number | null;
  db_duration_ms: number | null;
  error_type: string | null;
  level: string;
  message: string;
}

export interface ComparisonWindow {
  sample_seconds: number;
  healthy_instances: number;
  target_rps: number;
  actual_dispatched_rps: number;
  successful_rps: number;
  failed_rps: number;
  error_percentage: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  p99_latency_ms: number;
  total_app_cpu_cores: number;
  per_instance_cpu_cores: number;
  total_app_memory_mib: number;
  per_instance_memory_mib: number;
  database_cpu_pct: number;
  database_connections: number;
  database_inserts_per_sec: number;
  host_cpu_utilization_pct: number;
}

export interface ScalingComparisonItem {
  id: string;
  action: string;
  instance_id: string;
  started_at: string;
  completed_at: string;
  before: ComparisonWindow;
  after: ComparisonWindow;
  calculations: {
    throughput_improvement_pct: number | null;
    p95_latency_improvement_pct: number | null;
    p99_latency_improvement_pct: number | null;
    scaling_efficiency_pct: number | null;
  };
  warnings: string[];
  methodology_note: string;
}

export interface SingleRequestTrace {
  correlation_id: string;
  request_id: string;
  payload: {
    request_id: string;
    customer_id: number;
    agent_id: number;
    rating: number;
  };
  http_status: number | null;
  handled_by_instance: string;
  roundtrip_ms: number;
  total_lifecycle_ms: number;
  verified_in_postgres: boolean;
  verified_record: RatingRecord | null;
  stages: Array<{
    stage: number;
    name: string;
    timestamp: string | null;
    duration_ms: number;
    status: string;
    detail: string;
  }>;
}

export interface RatingRecord {
  id: number;
  request_id: string;
  customer_id: number;
  agent_id: number;
  rating: number;
  instance_id: string;
  created_at: string;
}

export interface LearningStep {
  step: number;
  title: string;
  objective: string;
  current_architecture: string;
  configuration: string;
  action_to_perform: string;
  metrics_to_observe: string;
  expected_behavior: string;
  actual_observed_behavior: string;
  explanation: string;
  interview_question: string;
  trade_offs: string;
}

export interface DashboardState {
  timestamp: string;
  experiment: {
    id: string;
    name: string;
    created_at: string;
    status: string;
    duration_sec: number;
    healthy_instances: number;
    total_api_instances: number;
    max_api_replicas: number;
    running_containers: number;
    total_containers: number;
    allocated_app_cpu: number;
    allocated_app_memory_mib: number;
    load_mode: string;
    bottleneck_hypothesis: BottleneckHypothesis;
  };
  host: HostTelemetry;
  load_generator: LoadGeneratorTelemetry;
  haproxy: HAProxyTelemetry;
  instances: ApiInstanceTelemetry[];
  database: DatabaseTelemetry;
  diagnostics: {
    hypothesis: BottleneckHypothesis;
    anomalies: AnomalyAlert[];
  };
  comparison: {
    active_capture: {
      id: string;
      action: string;
      instance_id: string;
      phase: string;
      collected_after_seconds: number;
      required_window_seconds: number;
    } | null;
    latest: ScalingComparisonItem | null;
    history: ScalingComparisonItem[];
  };
  learning: {
    steps: LearningStep[];
    encyclopedia: Array<{ question: string; answer: string }>;
  };
  last_single_trace: SingleRequestTrace | null;
  logs: {
    sample_rate: number;
    load_generator: LogEntry[];
    load_balancer: LogEntry[];
    api_instances: LogEntry[];
    database: LogEntry[];
    infrastructure: LogEntry[];
  };
}
