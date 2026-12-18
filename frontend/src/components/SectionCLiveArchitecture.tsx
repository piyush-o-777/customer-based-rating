import React, { useState } from 'react';
import { ArrowRight, Cpu, Database, Layers, Network, Users } from 'lucide-react';
import type { DashboardState } from '../types';
import { Modal, SectionCard, StatusBadge, fmtNum, resolveTone } from './UiPrimitives';

type SelectedNode =
  | { kind: 'customers' }
  | { kind: 'generator' }
  | { kind: 'haproxy' }
  | { kind: 'instance'; id: string }
  | { kind: 'postgres' }
  | null;

export const SectionCLiveArchitecture: React.FC<{ state: DashboardState }> = ({
  state,
}) => {
  const { load_generator: lg, haproxy: hp, instances, database: db } = state;
  const [selected, setSelected] = useState<SelectedNode>(null);

  const toneBorder = (status: string) => {
    const t = resolveTone(status);
    if (t === 'healthy') return 'border-emerald-600/80 bg-emerald-950/20';
    if (t === 'active') return 'border-blue-600/80 bg-blue-950/20';
    if (t === 'degraded') return 'border-amber-600/80 bg-amber-950/25';
    if (t === 'failed') return 'border-rose-600/90 bg-rose-950/35';
    return 'border-slate-700 bg-[#0a0f18]';
  };

  const selectedInstance =
    selected?.kind === 'instance'
      ? instances.find((i) => i.instance_id === selected.id)
      : null;

  return (
    <SectionCard
      id="section-c"
      code="SEC-C"
      title="Live Architecture Topology"
      subtitle="Click any active node to inspect real-time socket, container, and database metrics (no per-request animations)"
    >
      <div className="flex flex-col lg:flex-row items-stretch lg:items-center justify-between gap-2 overflow-x-auto py-1">
        {/* 1. Synthetic Customers */}
        <button
          onClick={() => setSelected({ kind: 'customers' })}
          className="text-left min-w-[165px] p-3 rounded border border-slate-700 bg-[#0a0f18] hover:border-blue-500 transition-colors"
        >
          <div className="flex items-center justify-between mb-1">
            <Users className="w-4 h-4 text-slate-300" />
            <StatusBadge
              label={lg.status === 'RUNNING' ? 'ACTIVE' : 'IDLE'}
            />
          </div>
          <div className="text-xs font-semibold text-slate-100">
            Synthetic Customers
          </div>
          <div className="text-[11px] font-mono text-slate-400 mt-1">
            1M Cust → 100k Agents
          </div>
          <div className="text-[11px] font-mono text-blue-300 tabular-nums">
            Mode: {lg.config?.mode || 'constant'}
          </div>
        </button>

        {/* Edge 1 */}
        <div className="flex flex-col items-center justify-center px-1 text-[11px] font-mono text-slate-400 shrink-0">
          <span className="text-blue-300 tabular-nums">
            {fmtNum(lg.configured_target_rps, 0)} req/s
          </span>
          <ArrowRight className="w-4 h-4 text-slate-500 my-0.5" />
          <span className="text-[10px] text-slate-500">open-loop</span>
        </div>

        {/* 2. Load Generator */}
        <button
          onClick={() => setSelected({ kind: 'generator' })}
          className={`text-left min-w-[180px] p-3 rounded border hover:border-blue-400 transition-colors ${toneBorder(
            lg.status
          )}`}
        >
          <div className="flex items-center justify-between mb-1">
            <Cpu className="w-4 h-4 text-blue-300" />
            <StatusBadge label={lg.status} />
          </div>
          <div className="text-xs font-semibold text-slate-100">
            Load Generator
          </div>
          <div className="text-[11px] font-mono text-slate-300 tabular-nums mt-1">
            Disp: {fmtNum(lg.actual_dispatched_rps, 1)} RPS
          </div>
          <div className="text-[11px] font-mono text-slate-400 tabular-nums">
            In-Flight: {lg.in_flight_requests}/{lg.max_concurrency}
          </div>
        </button>

        {/* Edge 2 */}
        <div className="flex flex-col items-center justify-center px-1 text-[11px] font-mono text-slate-400 shrink-0">
          <span className="text-emerald-300 tabular-nums">
            {fmtNum(lg.actual_dispatched_rps, 1)} RPS
          </span>
          <ArrowRight className="w-4 h-4 text-slate-500 my-0.5" />
          <span className="text-[10px] text-slate-500">HTTP/1.1</span>
        </div>

        {/* 3. HAProxy */}
        <button
          onClick={() => setSelected({ kind: 'haproxy' })}
          className={`text-left min-w-[185px] p-3 rounded border hover:border-blue-400 transition-colors ${toneBorder(
            hp.available ? (hp.active_backends ? 'HEALTHY' : 'FAILED') : 'OFFLINE'
          )}`}
        >
          <div className="flex items-center justify-between mb-1">
            <Network className="w-4 h-4 text-emerald-300" />
            <StatusBadge
              label={
                hp.available
                  ? `${hp.active_backends ?? 0} UP`
                  : 'UNREACHABLE'
              }
              tone={
                hp.available && (hp.active_backends ?? 0) > 0
                  ? 'healthy'
                  : 'failed'
              }
            />
          </div>
          <div className="text-xs font-semibold text-slate-100">
            HAProxy Load Balancer
          </div>
          <div className="text-[11px] font-mono text-slate-300 tabular-nums mt-1">
            Out: {fmtNum(hp.frontend?.requests_per_sec ?? 0, 1)} RPS
          </div>
          <div className="text-[11px] font-mono text-slate-400 tabular-nums">
            roundrobin | retries 0
          </div>
        </button>

        {/* Edge 3 */}
        <div className="flex flex-col items-center justify-center px-1 text-[11px] font-mono text-slate-400 shrink-0">
          <span className="text-slate-300 tabular-nums">split</span>
          <ArrowRight className="w-4 h-4 text-slate-500 my-0.5" />
          <span className="text-[10px] text-slate-500">per-req</span>
        </div>

        {/* 4. Dynamic FastAPI Instances Column */}
        <div className="flex flex-col gap-1.5 min-w-[235px]">
          {instances.length === 0 && (
            <div className="p-3 rounded border border-rose-800 bg-rose-950/30 text-xs font-mono text-rose-300">
              No FastAPI containers present
            </div>
          )}
          {instances.map((inst) => {
            const lbShare = inst.haproxy?.traffic_share_live_pct ?? 0;
            return (
              <button
                key={inst.instance_id}
                onClick={() =>
                  setSelected({ kind: 'instance', id: inst.instance_id })
                }
                className={`text-left px-3 py-2 rounded border hover:border-blue-400 transition-colors ${toneBorder(
                  inst.health_status
                )}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-mono font-bold text-slate-100 flex items-center gap-1.5">
                    <Layers className="w-3.5 h-3.5 text-slate-400" />
                    {inst.instance_id}
                  </span>
                  <StatusBadge label={inst.health_status} />
                </div>
                <div className="flex items-center justify-between text-[11px] font-mono text-slate-300 tabular-nums mt-1">
                  <span>{fmtNum(inst.rates.incoming_rps, 1)} RPS ({fmtNum(lbShare, 0)}%)</span>
                  <span>CPU {fmtNum(inst.cpu_quota_utilization_pct, 0)}%</span>
                </div>
              </button>
            );
          })}
        </div>

        {/* Edge 4 */}
        <div className="flex flex-col items-center justify-center px-1 text-[11px] font-mono text-slate-400 shrink-0">
          <span className="text-emerald-300 tabular-nums">
            {fmtNum(db.records_inserted_per_sec ?? 0, 1)} ins/s
          </span>
          <ArrowRight className="w-4 h-4 text-slate-500 my-0.5" />
          <span className="text-[10px] text-slate-500">asyncpg</span>
        </div>

        {/* 5. PostgreSQL */}
        <button
          onClick={() => setSelected({ kind: 'postgres' })}
          className={`text-left min-w-[190px] p-3 rounded border hover:border-blue-400 transition-colors ${toneBorder(
            db.status
          )}`}
        >
          <div className="flex items-center justify-between mb-1">
            <Database className="w-4 h-4 text-emerald-300" />
            <StatusBadge label={db.status} />
          </div>
          <div className="text-xs font-semibold text-slate-100">
            PostgreSQL 16
          </div>
          <div className="text-[11px] font-mono text-slate-300 tabular-nums mt-1">
            Commits: {fmtNum(db.transactions?.commits_per_sec ?? 0, 1)}/s
          </div>
          <div className="text-[11px] font-mono text-slate-400 tabular-nums">
            Disk: {fmtNum(db.storage?.database_size_mib ?? null, 1)} MiB
          </div>
        </button>
      </div>

      {/* Component Inspector Modal */}
      {selected && (
        <Modal
          title={`Component Telemetry Inspector — ${
            selected.kind === 'instance' ? selected.id : selected.kind.toUpperCase()
          }`}
          onClose={() => setSelected(null)}
        >
          {selected.kind === 'customers' && (
            <div className="space-y-2 text-xs font-mono text-slate-300">
              <div>Customer ID Domain: 1 .. 1,000,000</div>
              <div>Support Agent ID Domain: 1 .. 100,000</div>
              <div>Rating Values: Integer 1 .. 5</div>
              <div>Active Traffic Mode: {lg.config?.mode}</div>
              <div>UUID Idempotency: Unique UUIDv4 generated per logical request</div>
            </div>
          )}

          {selected.kind === 'generator' && (
            <pre className="text-[11px] font-mono text-slate-200 bg-[#090d14] p-3 rounded border border-slate-800 overflow-x-auto">
              {JSON.stringify(
                {
                  status: lg.status,
                  configured_target_rps: lg.configured_target_rps,
                  actual_dispatched_rps: lg.actual_dispatched_rps,
                  successful_rps: lg.successful_rps,
                  committed_writes_rps: lg.committed_writes_rps,
                  in_flight: lg.in_flight_requests,
                  max_concurrency: lg.max_concurrency,
                  generator_cpu_pct: lg.generator_cpu_pct,
                  generator_memory_mib: lg.generator_memory_mib,
                  scheduler_lag_ms: lg.scheduler_lag_ms,
                  instance_distribution: lg.instance_distribution,
                },
                null,
                2
              )}
            </pre>
          )}

          {selected.kind === 'haproxy' && (
            <pre className="text-[11px] font-mono text-slate-200 bg-[#090d14] p-3 rounded border border-slate-800 overflow-x-auto">
              {JSON.stringify(hp, null, 2)}
            </pre>
          )}

          {selected.kind === 'instance' && selectedInstance && (
            <pre className="text-[11px] font-mono text-slate-200 bg-[#090d14] p-3 rounded border border-slate-800 overflow-x-auto">
              {JSON.stringify(selectedInstance, null, 2)}
            </pre>
          )}

          {selected.kind === 'postgres' && (
            <pre className="text-[11px] font-mono text-slate-200 bg-[#090d14] p-3 rounded border border-slate-800 overflow-x-auto">
              {JSON.stringify(db, null, 2)}
            </pre>
          )}
        </Modal>
      )}
    </SectionCard>
  );
};
