import type { DashboardState, RatingRecord, SingleRequestTrace } from './types';

async function requestJson<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const method = (options.method || 'GET').toUpperCase();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options.headers as Record<string, string> | undefined),
  };
  if (method !== 'GET') {
    headers['X-SDL-Control'] = '1';
  }
  const resp = await fetch(path, {
    ...options,
    method,
    headers,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const detail =
      typeof data?.detail === 'string'
        ? data.detail
        : JSON.stringify(data?.detail || data || resp.statusText);
    throw new Error(detail);
  }
  return data as T;
}

export const controlApi = {
  getMetrics: () => requestJson<DashboardState>('/control/metrics'),

  startLoad: (config?: Record<string, unknown>) =>
    requestJson('/control/load/start', {
      method: 'POST',
      body: config ? JSON.stringify(config) : undefined,
    }),
  pauseLoad: () => requestJson('/control/load/pause', { method: 'POST' }),
  resumeLoad: () => requestJson('/control/load/resume', { method: 'POST' }),
  stopLoad: () => requestJson('/control/load/stop', { method: 'POST' }),
  emergencyStop: () =>
    requestJson('/control/load/emergency-stop', { method: 'POST' }),
  resetCounters: () => requestJson('/control/load/reset', { method: 'POST' }),
  updateLoadConfig: (config: Record<string, unknown>) =>
    requestJson('/control/load/config', {
      method: 'PATCH',
      body: JSON.stringify(config),
    }),

  renameExperiment: (name: string, resetCounters = false) =>
    requestJson('/control/experiments', {
      method: 'POST',
      body: JSON.stringify({ name, reset_counters: resetCounters }),
    }),
  exportExperiment: (expId: string) =>
    requestJson<Record<string, unknown>>(`/control/experiments/${expId}/export`),

  launchInstance: (params: {
    cpu_limit: number;
    memory_limit_mib: number;
    uvicorn_workers: number;
    db_pool_max_size: number;
  }) =>
    requestJson('/control/instances', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
  instanceAction: (
    instanceId: string,
    action: 'start' | 'stop' | 'restart' | 'kill' | 'drain'
  ) =>
    requestJson(`/control/instances/${instanceId}/${action}`, {
      method: 'POST',
    }),
  removeInstance: (instanceId: string) =>
    requestJson(`/control/instances/${instanceId}`, { method: 'DELETE' }),
  getInstanceLogs: (instanceId: string, tail = 150) =>
    requestJson<{ identifier: string; lines: string[] }>(
      `/control/instances/${instanceId}/logs?tail=${tail}`
    ),

  setCpuWorkload: (cpuBurnMs: number, instanceId?: string) =>
    requestJson('/control/workload/cpu', {
      method: 'POST',
      body: JSON.stringify({
        cpu_burn_ms: cpuBurnMs,
        instance_id: instanceId ?? null,
      }),
    }),
  setLogSampling: (sampleRate: number) =>
    requestJson('/control/logs/sampling', {
      method: 'PATCH',
      body: JSON.stringify({ sample_rate: sampleRate }),
    }),

  databaseAction: (action: 'start' | 'stop' | 'restart') =>
    requestJson(`/control/database/${action}`, { method: 'POST' }),
  reconcileDatabase: () =>
    requestJson('/control/database/reconcile', { method: 'POST' }),
  cleanupDatabase: (confirmation: string) =>
    requestJson('/control/database/cleanup', {
      method: 'POST',
      body: JSON.stringify({ confirmation }),
    }),
  getRecords: (params: {
    limit?: number;
    request_id?: string;
    agent_id?: string;
    instance_id?: string;
  }) => {
    const qs = new URLSearchParams();
    qs.set('limit', String(params.limit ?? 50));
    if (params.request_id?.trim()) qs.set('request_id', params.request_id.trim());
    if (params.agent_id?.trim()) qs.set('agent_id', params.agent_id.trim());
    if (params.instance_id?.trim()) qs.set('instance_id', params.instance_id.trim());
    return requestJson<{
      available: boolean;
      reason?: string;
      count: number;
      records: RatingRecord[];
    }>(`/control/database/records?${qs.toString()}`);
  },
  traceSingleRequest: (payload?: {
    customer_id?: number;
    agent_id?: number;
    rating?: number;
  }) =>
    requestJson<SingleRequestTrace>('/control/trace-single-request', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    }),
};
