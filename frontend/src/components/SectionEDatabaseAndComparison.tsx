import React, { useState } from 'react';
import { CheckCircle2, Database, Scale } from 'lucide-react';
import { controlApi } from '../api';
import type { DashboardState, DatabaseTelemetry, ScalingComparisonItem } from '../types';
import {
  MetricCell,
  SectionCard,
  StatusBadge,
  UtilizationBar,
  fmtNum,
} from './UiPrimitives';

export const SectionEDatabaseAndComparison: React.FC<{
  database: DatabaseTelemetry;
  comparison: DashboardState['comparison'];
  appMemorySumMib: number;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ database: db, comparison, appMemorySumMib, onError, onNotice }) => {
  const [reconciling, setReconciling] = useState(false);
  const [selectedCompIdx, setSelectedCompIdx] = useState(0);

  const handleReconcile = async () => {
    setReconciling(true);
    try {
      const res: any = await controlApi.reconcileDatabase();
      onNotice(
        `Exact reconciliation: ${fmtNum(res.exact_total_records)} rows, ${fmtNum(
          res.exact_unique_request_ids
        )} unique request_ids (${res.query_duration_ms} ms)`
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setReconciling(false);
    }
  };

  const history = comparison?.history || [];
  const activeComp: ScalingComparisonItem | null =
    history[selectedCompIdx] || comparison?.latest || null;

  return (
    <div className="space-y-4">
      {/* SECTION E: PostgreSQL Monitoring */}
      <SectionCard
        id="section-e"
        code="SEC-E"
        title="PostgreSQL Database Monitoring"
        subtitle="Live pg_stat_* & pg_database_size catalog telemetry (no per-second COUNT(*) full table scans)"
        rightSlot={
          <div className="flex items-center gap-2">
            <button
              disabled={reconciling || !db.available}
              onClick={handleReconcile}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium bg-emerald-800 hover:bg-emerald-700 disabled:opacity-40 text-white"
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              {reconciling ? 'Reconciling...' : 'Exact DB Reconcile'}
            </button>
            <StatusBadge label={db.status} />
          </div>
        }
      >
        {!db.available && (
          <div className="mb-3 bg-rose-950/60 border border-rose-800 rounded p-2.5 text-xs font-mono text-rose-200">
            <strong>PostgreSQL Unavailable (STALE / N/A):</strong> {db.reason || 'Connection failed'} | Sampled at{' '}
            {db.sampled_at}
          </div>
        )}

        {db.storage?.storage_warning && (
          <div className="mb-3 bg-amber-950/60 border border-amber-700 rounded p-2 text-xs font-mono text-amber-200">
            {db.storage.storage_warning}
          </div>
        )}

        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2">
          <MetricCell
            label="DB Availability"
            value={db.available ? 'ONLINE' : 'OFFLINE'}
            subValue={db.sampled_at ? db.sampled_at.slice(11, 19) : 'N/A'}
            highlight={db.available ? 'healthy' : 'failed'}
          />
          <MetricCell
            label="Est. Live Records"
            value={db.available ? fmtNum(db.estimated_total_records) : 'N/A'}
            subValue="pg_stat_user_tables (est.)"
          />
          <MetricCell
            label="Records Inserted/s"
            value={
              db.available ? `${fmtNum(db.records_inserted_per_sec, 1)} /s` : 'N/A'
            }
            subValue={`Cumul: ${fmtNum(db.cumulative_tuple_inserts)}`}
            highlight="healthy"
          />
          <MetricCell
            label="Exact Unique UUIDs"
            value={
              db.last_exact_reconciliation
                ? fmtNum(db.last_exact_reconciliation.exact_unique_request_ids)
                : 'Click Reconcile'
            }
            subValue={
              db.last_exact_reconciliation
                ? `Exact rows: ${fmtNum(db.last_exact_reconciliation.exact_total_records)}`
                : 'On-demand exact count'
            }
          />
          <MetricCell
            label="DB Disk Size"
            value={
              db.storage ? `${fmtNum(db.storage.database_size_mib, 2)} MiB` : 'N/A'
            }
            subValue="pg_database_size"
          />
          <MetricCell
            label="Ratings Table Heap"
            value={
              db.storage
                ? `${fmtNum(db.storage.ratings_table_heap_mib, 2)} MiB`
                : 'N/A'
            }
            subValue={`Total rel: ${fmtNum(db.storage?.ratings_total_relation_mib, 2)} MiB`}
          />
          <MetricCell
            label="Ratings Index Size"
            value={
              db.storage
                ? `${fmtNum(db.storage.ratings_indexes_mib, 2)} MiB`
                : 'N/A'
            }
            subValue={`Growth: ${fmtNum(db.storage?.disk_growth_mib_per_sec, 4)} MiB/s`}
          />
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 mt-2">
          <MetricCell
            label="PG Container RAM"
            value={
              db.container?.memory_usage_mib !== null
                ? `${fmtNum(db.container.memory_usage_mib, 1)} MiB`
                : 'N/A'
            }
            subValue={`Limit: ${fmtNum(db.container?.memory_limit_mib, 0)} MiB`}
          />
          <MetricCell
            label="PG CPU Quota %"
            value={
              db.container?.cpu_quota_utilization_pct !== null
                ? `${fmtNum(db.container.cpu_quota_utilization_pct, 1)}%`
                : 'N/A'
            }
            subValue={`Raw: ${fmtNum(db.container?.raw_cpu_cores, 3)} cores`}
          />
          <MetricCell
            label="Active / Idle Conns"
            value={
              db.connections
                ? `${db.connections.active} / ${db.connections.idle}`
                : 'N/A'
            }
            subValue={`Max: ${db.connections?.max_connections ?? 'N/A'}`}
          />
          <MetricCell
            label="Waiting / Lock Waits"
            value={
              db.connections
                ? `${db.connections.waiting_queries} / ${db.connections.lock_waits}`
                : 'N/A'
            }
            highlight={
              (db.connections?.lock_waits ?? 0) > 0 ? 'degraded' : undefined
            }
          />
          <MetricCell
            label="Commits / Rollbacks"
            value={
              db.transactions
                ? `${fmtNum(db.transactions.commits_per_sec, 1)} / ${fmtNum(
                    db.transactions.rollbacks_per_sec,
                    1
                  )} /s`
                : 'N/A'
            }
            subValue={`Deadlocks: ${db.transactions?.deadlocks ?? 0}`}
          />
          <MetricCell
            label="Avg Insert Latency"
            value={
              db.latencies?.avg_insert_latency_ms !== null &&
              db.latencies?.avg_insert_latency_ms !== undefined
                ? `${fmtNum(db.latencies.avg_insert_latency_ms, 2)} ms`
                : 'N/A (idle)'
            }
            subValue="SQL + WAL commit"
          />
          <MetricCell
            label="Avg Pool Acquire"
            value={
              db.latencies?.avg_connection_acquire_latency_ms !== null &&
              db.latencies?.avg_connection_acquire_latency_ms !== undefined
                ? `${fmtNum(db.latencies.avg_connection_acquire_latency_ms, 2)} ms`
                : 'N/A (idle)'
            }
            subValue="asyncpg wait"
          />
        </div>

        {/* Storage vs Runtime Memory Distinction Callout */}
        <div className="mt-3 bg-[#0a0f18] border border-slate-800 rounded p-2.5 grid grid-cols-1 lg:grid-cols-3 gap-3 text-[11px] font-mono">
          <div>
            <span className="text-slate-400">1. Persistent DB Disk Storage: </span>
            <span className="text-emerald-300 font-semibold">
              {fmtNum(db.storage?.database_size_mib, 2)} MiB
            </span>
            <p className="text-[10px] text-slate-500 mt-0.5">
              On-disk heap + B-tree indexes (`request_id`, `agent_id`, PK). Grows permanently with committed rows.
            </p>
          </div>
          <div>
            <span className="text-slate-400">2. PostgreSQL Runtime RAM: </span>
            <span className="text-blue-300 font-semibold">
              {fmtNum(db.container?.memory_usage_mib, 1)} /{' '}
              {fmtNum(db.container?.memory_limit_mib, 0)} MiB
            </span>
            <p className="text-[10px] text-slate-500 mt-0.5">
              `shared_buffers`, backend session memory & page cache inside the Postgres container.
            </p>
          </div>
          <div>
            <span className="text-slate-400">3. Total FastAPI Runtime RAM: </span>
            <span className="text-slate-200 font-semibold">
              {fmtNum(appMemorySumMib, 1)} MiB across replicas
            </span>
            <p className="text-[10px] text-slate-500 mt-0.5">
              Python interpreter, Uvicorn event loop, in-flight request objects & asyncpg connection buffers.
            </p>
          </div>
        </div>
      </SectionCard>

      {/* SECTION 19: Automatic Before & After Scaling Comparison */}
      <SectionCard
        id="section-comparison"
        code="SCALE-CMP"
        title="Automatic Before & After Scaling Comparison"
        subtitle="Snapshots preceding baseline window before scaling, waits warm-up period, and computes Scaling Efficiency"
        rightSlot={
          <div className="flex items-center gap-2">
            {comparison?.active_capture && (
              <StatusBadge
                label={`CAPTURING: ${comparison.active_capture.phase} (${comparison.active_capture.collected_after_seconds}/${comparison.active_capture.required_window_seconds}s)`}
                tone="active"
              />
            )}
            {history.length > 1 && (
              <select
                value={selectedCompIdx}
                onChange={(e) => setSelectedCompIdx(Number(e.target.value))}
                className="bg-[#090d14] border border-slate-700 rounded px-2 py-1 text-xs font-mono text-slate-200"
              >
                {history.map((item, idx) => (
                  <option key={item.id} value={idx}>
                    #{history.length - idx} {item.action} ({item.instance_id})
                  </option>
                ))}
              </select>
            )}
          </div>
        }
      >
        {!activeComp ? (
          <div className="text-xs font-mono text-slate-400 bg-[#0a0f18] border border-slate-800 rounded p-3 flex items-center gap-2">
            <Scale className="w-4 h-4 text-blue-400 shrink-0" />
            <span>
              No completed scaling comparison yet. Start traffic and click{' '}
              <strong className="text-slate-200">Launch New Instance</strong>,{' '}
              <strong className="text-slate-200">Clone</strong>,{' '}
              <strong className="text-slate-200">Drain</strong>, or{' '}
              <strong className="text-slate-200">Remove</strong> to automatically record Before & After windows.
            </span>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
              <MetricCell
                label="Throughput Improvement"
                value={
                  activeComp.calculations.throughput_improvement_pct !== null
                    ? `${activeComp.calculations.throughput_improvement_pct >= 0 ? '+' : ''}${fmtNum(
                        activeComp.calculations.throughput_improvement_pct,
                        2
                      )}%`
                    : 'N/A (0 base)'
                }
                subValue="(After - Before) / Before"
                highlight={
                  (activeComp.calculations.throughput_improvement_pct ?? 0) > 5
                    ? 'healthy'
                    : undefined
                }
              />
              <MetricCell
                label="P95 Latency Improvement"
                value={
                  activeComp.calculations.p95_latency_improvement_pct !== null
                    ? `${fmtNum(activeComp.calculations.p95_latency_improvement_pct, 2)}%`
                    : 'N/A'
                }
                subValue="(Before - After) / Before"
                highlight={
                  (activeComp.calculations.p95_latency_improvement_pct ?? 0) > 0
                    ? 'healthy'
                    : 'degraded'
                }
              />
              <MetricCell
                label="P99 Latency Improvement"
                value={
                  activeComp.calculations.p99_latency_improvement_pct !== null
                    ? `${fmtNum(activeComp.calculations.p99_latency_improvement_pct, 2)}%`
                    : 'N/A'
                }
                subValue="(Before - After) / Before"
              />
              <MetricCell
                label="Scaling Efficiency"
                value={
                  activeComp.calculations.scaling_efficiency_pct !== null
                    ? `${fmtNum(activeComp.calculations.scaling_efficiency_pct, 1)}%`
                    : 'N/A'
                }
                subValue="(Tput ratio / Replica ratio)"
                highlight="active"
              />
            </div>

            {activeComp.warnings.map((w, i) => (
              <div
                key={i}
                className="bg-amber-950/50 border border-amber-700/70 rounded px-3 py-2 text-xs font-mono text-amber-200"
              >
                Warning: {w}
              </div>
            ))}

            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono tabular-nums border-collapse">
                <thead>
                  <tr className="bg-[#121a28] text-slate-300 border-b border-slate-800 text-left">
                    <th className="py-1.5 px-3">Metric ({activeComp.action})</th>
                    <th className="py-1.5 px-3">Before Window</th>
                    <th className="py-1.5 px-3">After Warm-Up Window</th>
                    <th className="py-1.5 px-3">Delta</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {[
                    ['Healthy Instances', activeComp.before.healthy_instances, activeComp.after.healthy_instances, ''],
                    ['Target RPS', activeComp.before.target_rps, activeComp.after.target_rps, ' RPS'],
                    ['Actual Dispatched RPS', activeComp.before.actual_dispatched_rps, activeComp.after.actual_dispatched_rps, ' RPS'],
                    ['Successful RPS', activeComp.before.successful_rps, activeComp.after.successful_rps, ' RPS'],
                    ['Failed RPS', activeComp.before.failed_rps, activeComp.after.failed_rps, ' RPS'],
                    ['Error Percentage', activeComp.before.error_percentage, activeComp.after.error_percentage, '%'],
                    ['P50 Latency', activeComp.before.p50_latency_ms, activeComp.after.p50_latency_ms, ' ms'],
                    ['P95 Latency', activeComp.before.p95_latency_ms, activeComp.after.p95_latency_ms, ' ms'],
                    ['P99 Latency', activeComp.before.p99_latency_ms, activeComp.after.p99_latency_ms, ' ms'],
                    ['Total App CPU', activeComp.before.total_app_cpu_cores, activeComp.after.total_app_cpu_cores, ' cores'],
                    ['Per-Instance CPU', activeComp.before.per_instance_cpu_cores, activeComp.after.per_instance_cpu_cores, ' cores'],
                    ['Total App Memory', activeComp.before.total_app_memory_mib, activeComp.after.total_app_memory_mib, ' MiB'],
                    ['Per-Instance Memory', activeComp.before.per_instance_memory_mib, activeComp.after.per_instance_memory_mib, ' MiB'],
                    ['Database CPU Quota', activeComp.before.database_cpu_pct, activeComp.after.database_cpu_pct, '%'],
                    ['Database Connections', activeComp.before.database_connections, activeComp.after.database_connections, ''],
                    ['Database Inserts/sec', activeComp.before.database_inserts_per_sec, activeComp.after.database_inserts_per_sec, ' /s'],
                    ['Host CPU Utilization', activeComp.before.host_cpu_utilization_pct, activeComp.after.host_cpu_utilization_pct, '%'],
                  ].map(([label, bVal, aVal, unit]) => {
                    const b = Number(bVal);
                    const a = Number(aVal);
                    const diff = a - b;
                    return (
                      <tr key={String(label)} className="hover:bg-slate-900/50">
                        <td className="py-1 px-3 text-slate-300">{label}</td>
                        <td className="py-1 px-3 text-slate-400">
                          {fmtNum(b, 2)}
                          {unit}
                        </td>
                        <td className="py-1 px-3 text-slate-100">
                          {fmtNum(a, 2)}
                          {unit}
                        </td>
                        <td
                          className={`py-1 px-3 ${
                            diff > 0
                              ? 'text-blue-300'
                              : diff < 0
                              ? 'text-emerald-300'
                              : 'text-slate-500'
                          }`}
                        >
                          {diff > 0 ? '+' : ''}
                          {fmtNum(diff, 2)}
                          {unit}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="text-[11px] text-slate-400 font-mono">
              Note: {activeComp.methodology_note}
            </p>
          </div>
        )}
      </SectionCard>
    </div>
  );
};
