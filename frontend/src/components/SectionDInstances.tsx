import React, { useState } from 'react';
import {
  Copy,
  FileText,
  Flame,
  Play,
  Plus,
  RefreshCw,
  Settings,
  ShieldAlert,
  Skull,
  Square,
  Trash2,
  Wind,
} from 'lucide-react';
import { controlApi } from '../api';
import type { ApiInstanceTelemetry, DatabaseTelemetry } from '../types';
import {
  Modal,
  SectionCard,
  StatusBadge,
  UtilizationBar,
  fmtBytesPerSec,
  fmtDuration,
  fmtNum,
} from './UiPrimitives';

export const SectionDInstances: React.FC<{
  instances: ApiInstanceTelemetry[];
  maxReplicas: number;
  database: DatabaseTelemetry;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ instances, maxReplicas, database, onError, onNotice }) => {
  const [busyKey, setBusyKey] = useState<string | null>(null);

  // Launch / Clone Modal State
  const [showLaunch, setShowLaunch] = useState(false);
  const [launchTitle, setLaunchTitle] = useState('Launch New FastAPI Instance');
  const [cpuLimit, setCpuLimit] = useState(0.5);
  const [memLimit, setMemLimit] = useState(256);
  const [workers, setWorkers] = useState(1);
  const [poolMax, setPoolMax] = useState(20);

  // Logs & Config Modals
  const [logsModal, setLogsModal] = useState<{ id: string; lines: string[] } | null>(
    null
  );
  const [configModal, setConfigModal] = useState<ApiInstanceTelemetry | null>(null);

  const anyCpuWorkloadEnabled = instances.some(
    (i) => i.app_metrics?.experimental_cpu_workload_enabled
  );
  const activeCpuBurnMs = Math.max(
    0,
    ...instances.map((i) => Number(i.app_metrics?.experimental_cpu_burn_ms || 0))
  );

  const exec = async (key: string, label: string, fn: () => Promise<unknown>) => {
    setBusyKey(key);
    try {
      await fn();
      onNotice(label);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  const openFreshLaunchModal = () => {
    setLaunchTitle('Launch New FastAPI Instance');
    setCpuLimit(0.5);
    setMemLimit(256);
    setWorkers(1);
    setPoolMax(20);
    setShowLaunch(true);
  };

  const openCloneModal = (inst: ApiInstanceTelemetry) => {
    setLaunchTitle(`Clone Configuration from ${inst.instance_id}`);
    setCpuLimit(inst.allocated_cpu_cores || 0.5);
    setMemLimit(Math.round(inst.allocated_memory_mib || 256));
    setWorkers(Number(inst.env?.UVICORN_WORKERS || inst.app_metrics?.worker_count_configured || 1));
    setPoolMax(Number(inst.env?.DB_POOL_MAX_SIZE || inst.app_metrics?.db_pool?.per_worker_max || 20));
    setShowLaunch(true);
  };

  const viewLogs = async (instanceId: string) => {
    setBusyKey(`logs-${instanceId}`);
    try {
      const res = await controlApi.getInstanceLogs(instanceId, 150);
      setLogsModal({ id: instanceId, lines: res.lines });
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <SectionCard
      id="section-d"
      code="SEC-D"
      title={`Application Instances & Fault Injection (${instances.length} / ${maxReplicas} Replicas)`}
      subtitle="Real Docker resource limits, cgroup CPU quota & CFS throttling, asyncpg pool saturation, and live horizontal scaling"
      rightSlot={
        <div className="flex flex-wrap items-center gap-2">
          <button
            disabled={busyKey !== null || instances.length >= maxReplicas}
            onClick={openFreshLaunchModal}
            className="inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white"
          >
            <Plus className="w-3.5 h-3.5" /> Launch New Instance
          </button>
        </div>
      }
    >
      {/* Prominent Experimental CPU-Intensive Workload Banner when active */}
      {anyCpuWorkloadEnabled && (
        <div className="mb-3 bg-amber-950/60 border border-amber-600/80 rounded px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs font-mono text-amber-200">
          <div className="flex items-center gap-2">
            <Flame className="w-4 h-4 text-amber-400" />
            <span>
              <strong>EXPERIMENTAL CPU WORKLOAD ENABLED:</strong> Each rating POST performs{' '}
              <strong>{activeCpuBurnMs} ms</strong> of synchronous SHA-256 hashing inside FastAPI workers to demonstrate CPU-bound saturation.
            </span>
          </div>
          <button
            onClick={() =>
              exec('cpu-off', 'Disabled experimental CPU workload', () =>
                controlApi.setCpuWorkload(0)
              )
            }
            className="px-2.5 py-1 rounded bg-amber-700 hover:bg-amber-600 text-white font-semibold"
          >
            Disable CPU Workload (0 ms)
          </button>
        </div>
      )}

      {/* Manual Fault Injection & Controlled Workload Bar (Explicitly Separated from Natural Overload) */}
      <div className="mb-4 bg-[#0a0f18] border border-slate-800 rounded p-2.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="inline-flex items-center gap-1 font-mono font-semibold text-rose-300 uppercase text-[11px]">
            <ShieldAlert className="w-3.5 h-3.5 text-rose-400" />
            Manual Lab Fault Injection:
          </span>
          <button
            disabled={busyKey !== null || !database.container?.running}
            onClick={() =>
              exec('db-stop', 'Stopped PostgreSQL container', () =>
                controlApi.databaseAction('stop')
              )
            }
            className="px-2 py-1 rounded text-[11px] font-mono bg-rose-950/80 hover:bg-rose-900 border border-rose-800 text-rose-200 disabled:opacity-40"
          >
            Stop Lab Database
          </button>
          <button
            disabled={busyKey !== null || database.container?.running}
            onClick={() =>
              exec('db-start', 'Started PostgreSQL container', () =>
                controlApi.databaseAction('start')
              )
            }
            className="px-2 py-1 rounded text-[11px] font-mono bg-emerald-950/80 hover:bg-emerald-900 border border-emerald-800 text-emerald-200 disabled:opacity-40"
          >
            Start Lab Database
          </button>
          <button
            disabled={busyKey !== null}
            onClick={() =>
              exec('db-restart', 'Restarted PostgreSQL container', () =>
                controlApi.databaseAction('restart')
              )
            }
            className="px-2 py-1 rounded text-[11px] font-mono bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 disabled:opacity-40"
          >
            Restart Lab Database
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-[11px] font-mono text-slate-400 mr-1">
            Controlled CPU Burn / Req:
          </span>
          {[0, 5, 15, 35].map((ms) => (
            <button
              key={ms}
              disabled={busyKey !== null}
              onClick={() =>
                exec(
                  `cpu-${ms}`,
                  ms === 0
                    ? 'Disabled experimental CPU burn'
                    : `Enabled ${ms} ms CPU burn per request`,
                  () => controlApi.setCpuWorkload(ms)
                )
              }
              className={`px-2 py-0.5 rounded text-[11px] font-mono border ${
                Math.round(activeCpuBurnMs) === ms
                  ? ms === 0
                    ? 'bg-slate-700 border-slate-500 text-white font-bold'
                    : 'bg-amber-700 border-amber-500 text-white font-bold'
                  : 'bg-[#111927] border-slate-700 text-slate-300 hover:border-slate-500'
              }`}
            >
              {ms === 0 ? 'OFF (0ms)' : `${ms}ms`}
            </button>
          ))}
        </div>
      </div>

      {/* Per-Instance Cards Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
        {instances.map((inst) => {
          const m = inst.app_metrics || {};
          const lat = m.response_latency;
          const pool = m.db_pool;
          const acqLat = m.db_acquire_latency;
          const insLat = m.db_insert_latency;
          const lb = inst.haproxy || {};

          return (
            <div
              key={inst.instance_id}
              className="bg-[#0a0f18] border border-slate-800 rounded-md p-3 flex flex-col justify-between space-y-3"
            >
              {/* Instance Header */}
              <div>
                <div className="flex items-center justify-between gap-2 border-b border-slate-800 pb-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-mono font-bold text-slate-100">
                        {inst.instance_id}
                      </span>
                      <StatusBadge label={inst.health_status} />
                      {inst.oom_killed && (
                        <StatusBadge label="OOM KILLED" tone="failed" />
                      )}
                    </div>
                    <div className="text-[10px] font-mono text-slate-500 mt-0.5">
                      CID: {inst.container_id} | IP: {inst.ip_address || 'N/A'} | LB:{' '}
                      {lb.status || 'MAINT'} ({fmtNum(lb.traffic_share_live_pct ?? 0, 1)}%)
                    </div>
                  </div>
                  <button
                    disabled={busyKey !== null || instances.length >= maxReplicas}
                    onClick={() => openCloneModal(inst)}
                    title="Clone this instance's CPU, memory, worker, and DB pool settings into a new replica"
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-[#131d2e] hover:bg-slate-800 border border-slate-700 text-blue-300 disabled:opacity-40"
                  >
                    <Copy className="w-3 h-3" /> Clone
                  </button>
                </div>

                {/* Utilization Bars */}
                <div className="space-y-2 mt-2.5">
                  <UtilizationBar
                    percent={inst.cpu_quota_utilization_pct}
                    label={`CPU Quota (${fmtNum(inst.raw_cpu_cores, 3)} / ${inst.allocated_cpu_cores} cores | raw ${fmtNum(inst.raw_cpu_docker_pct, 1)}%)`}
                    rightText={`${fmtNum(inst.cpu_quota_utilization_pct, 1)}%`}
                  />
                  <UtilizationBar
                    percent={inst.memory_utilization_pct}
                    label={`Memory (${fmtNum(inst.memory_usage_mib, 1)} / ${fmtNum(inst.allocated_memory_mib, 0)} MiB)`}
                    rightText={`${fmtNum(inst.memory_utilization_pct, 1)}%`}
                  />
                </div>

                {/* Full 34-Metric Dense Operations Grid */}
                <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[11px] font-mono tabular-nums mt-3 pt-2 border-t border-slate-800/80">
                  <div className="flex justify-between">
                    <span className="text-slate-500">Container:</span>
                    <span className="text-slate-200">{inst.status}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Readiness:</span>
                    <span className={inst.ready ? 'text-emerald-300' : 'text-rose-400'}>
                      {inst.readiness_detail}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Uptime:</span>
                    <span className="text-slate-200">{fmtDuration(inst.uptime_sec)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Restarts / Exit:</span>
                    <span className="text-slate-200">
                      {inst.restart_count} / {inst.exit_code}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">OOM Killed:</span>
                    <span className={inst.oom_killed ? 'text-rose-400 font-bold' : 'text-slate-300'}>
                      {inst.oom_killed ? 'YES' : 'NO'}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">CFS Throttled:</span>
                    <span className={inst.throttled_periods_delta > 0 ? 'text-amber-300' : 'text-slate-300'}>
                      {inst.throttled_periods_delta}/s ({inst.throttled_periods_total})
                    </span>
                  </div>

                  {/* Throughput */}
                  <div className="flex justify-between">
                    <span className="text-slate-500">Incoming RPS:</span>
                    <span className="text-blue-300">{fmtNum(inst.rates.incoming_rps, 1)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Completed RPS:</span>
                    <span className="text-slate-200">{fmtNum(inst.rates.completed_rps, 1)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Success RPS:</span>
                    <span className="text-emerald-300">{fmtNum(inst.rates.successful_rps, 1)}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Failed RPS:</span>
                    <span className={inst.rates.failed_rps > 0 ? 'text-rose-400' : 'text-slate-300'}>
                      {fmtNum(inst.rates.failed_rps, 1)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Active Reqs:</span>
                    <span className="text-slate-200">{m.active_requests ?? 0}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Total Processed:</span>
                    <span className="text-slate-200">{fmtNum(m.total_completed ?? 0)}</span>
                  </div>

                  {/* Response Times */}
                  <div className="flex justify-between">
                    <span className="text-slate-500">Avg Resp:</span>
                    <span className="text-slate-200">{fmtNum(lat?.avg_ms, 2)} ms</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">P50 Resp:</span>
                    <span className="text-slate-200">{fmtNum(lat?.p50_ms, 2)} ms</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">P95 Resp:</span>
                    <span className="text-slate-200">{fmtNum(lat?.p95_ms, 2)} ms</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">P99 Resp:</span>
                    <span className="text-slate-200">{fmtNum(lat?.p99_ms, 2)} ms</span>
                  </div>

                  {/* Database Pool & Event Loop */}
                  <div className="flex justify-between">
                    <span className="text-slate-500">DB Pool Size:</span>
                    <span className="text-slate-200">
                      {pool ? `${pool.pool_size} (max ${pool.total_pool_max})` : 'N/A'}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Pool InUse/Free:</span>
                    <span className="text-slate-200">
                      {pool ? `${pool.in_use} / ${pool.available}` : 'N/A'}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Pool Waiting:</span>
                    <span className={(pool?.waiting ?? 0) > 0 ? 'text-rose-400 font-bold' : 'text-slate-300'}>
                      {pool?.waiting ?? 0}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">DB Acquire:</span>
                    <span className="text-slate-200">{fmtNum(acqLat?.avg_ms, 2)} ms</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">DB Insert:</span>
                    <span className="text-slate-200">{fmtNum(insLat?.avg_ms, 2)} ms</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Loop Lag:</span>
                    <span className={(m.event_loop_lag_ms ?? 0) > 20 ? 'text-amber-300' : 'text-slate-200'}>
                      {fmtNum(m.event_loop_lag_ms, 2)} ms
                    </span>
                  </div>

                  {/* Network RX / TX */}
                  <div className="flex justify-between">
                    <span className="text-slate-500">Net RX:</span>
                    <span className="text-slate-300">
                      {fmtBytesPerSec(inst.network_rx_bytes_per_sec)}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-slate-500">Net TX:</span>
                    <span className="text-slate-300">
                      {fmtBytesPerSec(inst.network_tx_bytes_per_sec)}
                    </span>
                  </div>
                </div>
              </div>

              {/* Lifecycle Controls */}
              <div className="pt-2 border-t border-slate-800 flex flex-wrap gap-1">
                {!inst.running ? (
                  <button
                    disabled={busyKey !== null}
                    onClick={() =>
                      exec(`start-${inst.instance_id}`, `Started ${inst.instance_id}`, () =>
                        controlApi.instanceAction(inst.instance_id, 'start')
                      )
                    }
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-emerald-800 hover:bg-emerald-700 text-white disabled:opacity-40"
                  >
                    <Play className="w-3 h-3" /> Start
                  </button>
                ) : (
                  <button
                    disabled={busyKey !== null}
                    onClick={() =>
                      exec(`stop-${inst.instance_id}`, `Stopped ${inst.instance_id}`, () =>
                        controlApi.instanceAction(inst.instance_id, 'stop')
                      )
                    }
                    className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 disabled:opacity-40"
                  >
                    <Square className="w-3 h-3" /> Stop
                  </button>
                )}

                <button
                  disabled={busyKey !== null}
                  onClick={() =>
                    exec(`restart-${inst.instance_id}`, `Restarted ${inst.instance_id}`, () =>
                      controlApi.instanceAction(inst.instance_id, 'restart')
                    )
                  }
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 disabled:opacity-40"
                >
                  <RefreshCw className="w-3 h-3" /> Restart
                </button>

                <button
                  disabled={busyKey !== null || !inst.running}
                  onClick={() =>
                    exec(`drain-${inst.instance_id}`, `Draining ${inst.instance_id}`, () =>
                      controlApi.instanceAction(inst.instance_id, 'drain')
                    )
                  }
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-amber-950/80 hover:bg-amber-900 border border-amber-800 text-amber-200 disabled:opacity-40"
                >
                  <Wind className="w-3 h-3" /> Drain
                </button>

                <button
                  disabled={busyKey !== null || !inst.running}
                  onClick={() =>
                    exec(`kill-${inst.instance_id}`, `Sent SIGKILL to ${inst.instance_id}`, () =>
                      controlApi.instanceAction(inst.instance_id, 'kill')
                    )
                  }
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-rose-950/80 hover:bg-rose-900 border border-rose-800 text-rose-200 disabled:opacity-40"
                >
                  <Skull className="w-3 h-3" /> Kill
                </button>

                <button
                  disabled={busyKey !== null}
                  onClick={() =>
                    exec(`rm-${inst.instance_id}`, `Removed ${inst.instance_id}`, () =>
                      controlApi.removeInstance(inst.instance_id)
                    )
                  }
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-slate-900 hover:bg-rose-950 border border-slate-700 text-slate-300 hover:text-rose-200 disabled:opacity-40"
                >
                  <Trash2 className="w-3 h-3" /> Remove
                </button>

                <button
                  disabled={busyKey !== null}
                  onClick={() => viewLogs(inst.instance_id)}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-[#111927] hover:bg-slate-800 border border-slate-700 text-slate-300"
                >
                  <FileText className="w-3 h-3" /> Logs
                </button>

                <button
                  onClick={() => setConfigModal(inst)}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-mono bg-[#111927] hover:bg-slate-800 border border-slate-700 text-slate-300"
                >
                  <Settings className="w-3 h-3" /> Config
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Launch / Clone Configuration Modal */}
      {showLaunch && (
        <Modal title={launchTitle} onClose={() => setShowLaunch(false)}>
          <div className="space-y-3 text-xs">
            <p className="text-slate-400">
              Creates a genuine Docker container on the internal network with enforced cgroup CPU/RAM quotas, waits for{' '}
              <code className="font-mono text-slate-200">/health/ready</code>, and registers it with HAProxy without interrupting traffic.
            </p>
            <div className="grid grid-cols-2 gap-3">
              <label className="text-slate-300">
                CPU Limit (vCPU)
                <input
                  type="number"
                  step="0.25"
                  min={0.1}
                  max={4.0}
                  value={cpuLimit}
                  onChange={(e) => setCpuLimit(Number(e.target.value))}
                  className="mt-1 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-300">
                Memory Limit (MiB)
                <input
                  type="number"
                  step={64}
                  min={64}
                  max={2048}
                  value={memLimit}
                  onChange={(e) => setMemLimit(Number(e.target.value))}
                  className="mt-1 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-300">
                Uvicorn Worker Processes
                <input
                  type="number"
                  min={1}
                  max={8}
                  value={workers}
                  onChange={(e) => setWorkers(Number(e.target.value))}
                  className="mt-1 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-300">
                DB Pool Max (per worker)
                <input
                  type="number"
                  min={2}
                  max={100}
                  value={poolMax}
                  onChange={(e) => setPoolMax(Number(e.target.value))}
                  className="mt-1 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 font-mono text-slate-100"
                />
              </label>
            </div>
            <div className="text-[11px] font-mono text-slate-400 bg-[#090d14] border border-slate-800 rounded p-2">
              Total DB connections ceiling for this container: {workers * poolMax} | Restart policy: disabled (no) | Swap: disabled (MemorySwap == Memory)
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                onClick={() => setShowLaunch(false)}
                className="px-3 py-1.5 rounded bg-slate-800 text-slate-300"
              >
                Cancel
              </button>
              <button
                disabled={busyKey !== null}
                onClick={async () => {
                  await exec(
                    'launch-new',
                    `Launched & registered new FastAPI replica (${cpuLimit} vCPU, ${memLimit} MiB)`,
                    () =>
                      controlApi.launchInstance({
                        cpu_limit: cpuLimit,
                        memory_limit_mib: memLimit,
                        uvicorn_workers: workers,
                        db_pool_max_size: poolMax,
                      })
                  );
                  setShowLaunch(false);
                }}
                className="px-3.5 py-1.5 rounded bg-blue-600 hover:bg-blue-500 text-white font-semibold"
              >
                {busyKey === 'launch-new'
                  ? 'Launching & Health-Checking...'
                  : 'Create & Register Replica'}
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* Container Logs Modal */}
      {logsModal && (
        <Modal
          title={`Docker Container Logs — ${logsModal.id}`}
          onClose={() => setLogsModal(null)}
          maxWidth="max-w-4xl"
        >
          <pre className="text-[11px] font-mono text-slate-200 bg-[#070a10] border border-slate-800 rounded p-3 max-h-[65vh] overflow-auto whitespace-pre-wrap">
            {logsModal.lines.length > 0
              ? logsModal.lines.join('\n')
              : 'No log lines emitted yet.'}
          </pre>
        </Modal>
      )}

      {/* Effective Configuration Modal */}
      {configModal && (
        <Modal
          title={`Effective Container Configuration — ${configModal.instance_id}`}
          onClose={() => setConfigModal(null)}
        >
          <pre className="text-[11px] font-mono text-slate-200 bg-[#090d14] border border-slate-800 rounded p-3 overflow-x-auto">
            {JSON.stringify(
              {
                instance_id: configModal.instance_id,
                container_id: configModal.container_id,
                container_name: configModal.container_name,
                image: configModal.image,
                ip_address: configModal.ip_address,
                enforced_limits: {
                  allocated_cpu_cores: configModal.allocated_cpu_cores,
                  allocated_memory_mib: configModal.allocated_memory_mib,
                  swap_setting: configModal.swap_setting,
                  restart_policy: configModal.restart_policy,
                },
                environment: configModal.env,
                app_reported_config: configModal.app_metrics?.configuration,
              },
              null,
              2
            )}
          </pre>
        </Modal>
      )}
    </SectionCard>
  );
};
