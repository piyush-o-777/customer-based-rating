import React from 'react';
import { AlertTriangle, Cpu, HardDrive, Info, Server } from 'lucide-react';
import type { AnomalyAlert, HostTelemetry } from '../types';
import { StatusBadge, UtilizationBar, fmtNum } from './UiPrimitives';

export const HostResourceStrip: React.FC<{
  host: HostTelemetry;
  anomalies: AnomalyAlert[];
  sseConnected: boolean;
  lastTimestamp: string;
}> = ({ host, anomalies, sseConnected, lastTimestamp }) => {
  const isWsl = host.environment_type === 'docker_desktop_wsl2_vm';

  return (
    <div className="space-y-2">
      <header className="bg-[#0e141f] border border-slate-800 rounded-md px-4 py-2.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="p-1.5 rounded bg-blue-950/80 border border-blue-800/70 text-blue-300">
            <Server className="w-4 h-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-bold tracking-tight text-slate-100">
                SYSTEM DESIGN LAB — CUSTOMER RATING SERVICE
              </h1>
              <StatusBadge
                label={sseConnected ? 'SSE LIVE (1Hz)' : 'SSE RECONNECTING'}
                tone={sseConnected ? 'healthy' : 'degraded'}
              />
            </div>
            <p className="text-[11px] text-slate-400 font-mono">
              {host.operating_system || 'Docker Engine'} | Kernel {host.kernel_version || 'N/A'} | Docker {host.docker_version || 'N/A'} (cgroup v{host.cgroup_version || '2'})
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs font-mono tabular-nums">
          <div className="w-44">
            <UtilizationBar
              percent={host.host_cpu_utilization_pct}
              label={`Host CPU (${host.logical_cpus || 0} cores)`}
              rightText={`${fmtNum(host.host_cpu_utilization_pct, 1)}%`}
            />
          </div>
          <div className="w-48">
            <UtilizationBar
              percent={host.host_memory_utilization_pct}
              label="Host RAM"
              rightText={`${fmtNum(host.used_memory_mib, 0)} / ${fmtNum(host.total_memory_mib, 0)} MiB`}
            />
          </div>
          <div className="border-l border-slate-800 pl-3 text-[11px] text-slate-400">
            <div>
              App CPU Quotas:{' '}
              <span className={host.cpu_overcommitted ? 'text-amber-300 font-semibold' : 'text-slate-200'}>
                {fmtNum(host.sum_app_cpu_quotas, 2)} / {host.logical_cpus} vCPU
              </span>
            </div>
            <div>
              App Mem Limits:{' '}
              <span className="text-slate-200">
                {fmtNum(host.sum_app_memory_limits_mib, 0)} MiB
              </span>{' '}
              | Unalloc CPU: {fmtNum(host.remaining_unallocated_cpu_cores, 2)}
            </div>
          </div>
          <div className="border-l border-slate-800 pl-3 text-[10px] text-slate-500">
            UTC {lastTimestamp ? lastTimestamp.slice(11, 23) : '--:--:--'}
          </div>
        </div>
      </header>

      <div className="bg-[#0c1320] border border-slate-800/90 rounded px-3 py-1.5 flex items-start gap-2 text-[11px] text-slate-300">
        <Info className="w-3.5 h-3.5 text-blue-400 shrink-0 mt-0.5" />
        <div>
          <span className="font-semibold text-blue-300">
            {isWsl ? 'Docker Desktop WSL2 Linux VM Scope: ' : 'Native Linux Host Scope: '}
          </span>
          <span className="text-slate-400">{host.environment_explanation}</span>
        </div>
      </div>

      {host.overcommit_warnings && host.overcommit_warnings.length > 0 && (
        <div className="bg-amber-950/50 border border-amber-700/60 rounded px-3 py-2 space-y-1">
          {host.overcommit_warnings.map((w, idx) => (
            <div key={idx} className="flex items-center gap-2 text-xs font-mono text-amber-200">
              <Cpu className="w-3.5 h-3.5 text-amber-400 shrink-0" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      {anomalies.length > 0 && (
        <div className="bg-rose-950/40 border border-rose-800/70 rounded px-3 py-2">
          <div className="flex items-center gap-2 text-[11px] font-mono font-bold uppercase text-rose-300 mb-1">
            <AlertTriangle className="w-3.5 h-3.5 text-rose-400" />
            Active System Detections ({anomalies.length})
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-1.5">
            {anomalies.slice(0, 6).map((a, idx) => (
              <div
                key={`${a.code}-${a.component}-${idx}`}
                className={`text-[11px] font-mono px-2 py-1 rounded border ${
                  a.severity === 'critical'
                    ? 'bg-rose-950/70 border-rose-800 text-rose-200'
                    : 'bg-amber-950/60 border-amber-800/70 text-amber-200'
                }`}
              >
                <span className="font-bold">[{a.code}]</span> ({a.component}) {a.message}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
