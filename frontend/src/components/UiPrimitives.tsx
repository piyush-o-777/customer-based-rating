import React from 'react';
import { X } from 'lucide-react';

export type StatusTone = 'healthy' | 'degraded' | 'failed' | 'active' | 'offline';

export function resolveTone(status: string | undefined | null): StatusTone {
  const s = (status || '').toUpperCase();
  if (['HEALTHY', 'READY', 'ONLINE', 'UP', 'OK', 'LIVE', 'COMPLETED', 'CREATED'].includes(s)) {
    return 'healthy';
  }
  if (['RUNNING', 'ACTIVE', 'WARMING_UP', 'COLLECTING_AFTER', 'WAITING_FOR_HEALTH'].includes(s)) {
    return 'active';
  }
  if (['DEGRADED', 'DRAINING', 'DRAIN', 'PAUSED', 'WARNING', 'STALE'].includes(s)) {
    return 'degraded';
  }
  if (
    ['UNHEALTHY', 'CRASHED', 'OOM_KILLED', 'OFFLINE', 'DOWN', 'FAILED', 'CRITICAL', 'DB_UNAVAILABLE'].includes(s)
  ) {
    return 'failed';
  }
  return 'offline';
}

const TONE_STYLES: Record<StatusTone, string> = {
  healthy: 'bg-emerald-950/70 text-emerald-300 border-emerald-700/60',
  degraded: 'bg-amber-950/70 text-amber-300 border-amber-700/60',
  failed: 'bg-rose-950/80 text-rose-300 border-rose-700/70',
  active: 'bg-blue-950/80 text-blue-300 border-blue-700/60',
  offline: 'bg-slate-800/80 text-slate-400 border-slate-700/70',
};

const DOT_STYLES: Record<StatusTone, string> = {
  healthy: 'bg-emerald-400',
  degraded: 'bg-amber-400',
  failed: 'bg-rose-500',
  active: 'bg-blue-400',
  offline: 'bg-slate-500',
};

export const StatusBadge: React.FC<{ label: string; tone?: StatusTone }> = ({
  label,
  tone,
}) => {
  const resolved = tone ?? resolveTone(label);
  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-[11px] font-mono font-semibold border ${TONE_STYLES[resolved]}`}
    >
      <span className={`w-1.5 h-1.5 rounded-full ${DOT_STYLES[resolved]}`} />
      {label}
    </span>
  );
};

export const UtilizationBar: React.FC<{
  percent: number | null | undefined;
  label?: string;
  rightText?: string;
}> = ({ percent, label, rightText }) => {
  const pct = Math.max(0, Number.isFinite(percent as number) ? Number(percent) : 0);
  const clamped = Math.min(100, pct);
  let fill = 'bg-emerald-500';
  if (pct >= 90) fill = 'bg-rose-500';
  else if (pct >= 75) fill = 'bg-amber-500';
  else if (pct >= 45) fill = 'bg-blue-500';

  return (
    <div className="w-full">
      {(label || rightText) && (
        <div className="flex justify-between text-[11px] text-slate-400 mb-1 font-mono tabular-nums">
          <span>{label}</span>
          <span>{rightText ?? `${pct.toFixed(1)}%`}</span>
        </div>
      )}
      <div className="w-full h-1.5 bg-slate-800 rounded-sm overflow-hidden border border-slate-700/60">
        <div
          className={`h-full ${fill}`}
          style={{ width: `${clamped}%` }}
        />
      </div>
    </div>
  );
};

export const SectionCard: React.FC<{
  id?: string;
  code: string;
  title: string;
  subtitle?: string;
  rightSlot?: React.ReactNode;
  children: React.ReactNode;
}> = ({ id, code, title, subtitle, rightSlot, children }) => (
  <section
    id={id}
    className="bg-[#0e141f] border border-slate-800 rounded-md overflow-hidden"
  >
    <div className="px-4 py-2.5 bg-[#121a28] border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2.5">
        <span className="px-1.5 py-0.5 text-[10px] font-mono font-bold tracking-wider uppercase bg-slate-800 text-slate-300 border border-slate-700 rounded">
          {code}
        </span>
        <div>
          <h2 className="text-sm font-semibold text-slate-100 tracking-tight">
            {title}
          </h2>
          {subtitle && (
            <p className="text-[11px] text-slate-400">{subtitle}</p>
          )}
        </div>
      </div>
      {rightSlot && <div className="flex items-center gap-2">{rightSlot}</div>}
    </div>
    <div className="p-4">{children}</div>
  </section>
);

export const MetricCell: React.FC<{
  label: string;
  value: React.ReactNode;
  subValue?: React.ReactNode;
  highlight?: StatusTone;
}> = ({ label, value, subValue, highlight }) => {
  const valueColor =
    highlight === 'failed'
      ? 'text-rose-400'
      : highlight === 'degraded'
      ? 'text-amber-300'
      : highlight === 'healthy'
      ? 'text-emerald-300'
      : highlight === 'active'
      ? 'text-blue-300'
      : 'text-slate-100';

  return (
    <div className="bg-[#0a0f18] border border-slate-800/90 rounded px-3 py-2">
      <div className="text-[10px] uppercase tracking-wider text-slate-400 truncate">
        {label}
      </div>
      <div className={`text-sm font-mono font-semibold tabular-nums mt-0.5 ${valueColor}`}>
        {value}
      </div>
      {subValue && (
        <div className="text-[10px] font-mono text-slate-500 tabular-nums mt-0.5 truncate">
          {subValue}
        </div>
      )}
    </div>
  );
};

export const Modal: React.FC<{
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  maxWidth?: string;
}> = ({ title, onClose, children, maxWidth = 'max-w-xl' }) => (
  <div className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
    <div
      className={`bg-[#0e141f] border border-slate-700 rounded-md w-full ${maxWidth} max-h-[88vh] flex flex-col shadow-2xl`}
    >
      <div className="px-4 py-3 bg-[#121a28] border-b border-slate-800 flex items-center justify-between">
        <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
        <button
          onClick={onClose}
          className="text-slate-400 hover:text-slate-200 p-1 rounded hover:bg-slate-800"
        >
          <X className="w-4 h-4" />
        </button>
      </div>
      <div className="p-4 overflow-y-auto">{children}</div>
    </div>
  </div>
);

export function fmtNum(n: number | null | undefined, digits = 0): string {
  if (n === null || n === undefined || Number.isNaN(n)) return 'N/A';
  return n.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtBytesPerSec(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return 'N/A';
  if (bps < 1024) return `${bps.toFixed(0)} B/s`;
  if (bps < 1024 * 1024) return `${(bps / 1024).toFixed(1)} KiB/s`;
  return `${(bps / (1024 * 1024)).toFixed(2)} MiB/s`;
}

export function fmtDuration(sec: number | null | undefined): string {
  if (!sec || sec < 0) return '0s';
  const s = Math.floor(sec);
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m === 0) return `${rem}s`;
  const h = Math.floor(m / 60);
  if (h === 0) return `${m}m ${rem}s`;
  return `${h}h ${m % 60}m ${rem}s`;
}
