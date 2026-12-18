import React, { useEffect, useState } from 'react';
import { Sliders, Zap } from 'lucide-react';
import { controlApi } from '../api';
import type { LoadGeneratorTelemetry, LoadMode } from '../types';
import {
  MetricCell,
  SectionCard,
  StatusBadge,
  UtilizationBar,
  fmtNum,
} from './UiPrimitives';

const PRESETS = [10, 50, 100, 250, 500, 1000, 2000, 5000, 10000];

export const SectionBLoadGenerator: React.FC<{
  load: LoadGeneratorTelemetry;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ load, onError, onNotice }) => {
  const cfg = load.config;
  const lat = load.latency || {
    count: 0,
    avg_ms: 0,
    p50_ms: 0,
    p95_ms: 0,
    p99_ms: 0,
    max_ms: 0,
  };

  const [mode, setMode] = useState<LoadMode>(cfg?.mode || 'constant');
  const [targetRps, setTargetRps] = useState<number>(cfg?.target_rps || 100);
  const [maxConc, setMaxConc] = useState<number>(cfg?.max_concurrency || 200);
  const [timeoutSec, setTimeoutSec] = useState<number>(cfg?.request_timeout_sec || 5);
  const [durationSec, setDurationSec] = useState<number>(cfg?.duration_sec || 0);

  // Mode-specific fields
  const [rampStart, setRampStart] = useState<number>(cfg?.ramp_start_rps || 100);
  const [rampStep, setRampStep] = useState<number>(cfg?.ramp_step_rps || 100);
  const [rampInterval, setRampInterval] = useState<number>(cfg?.ramp_step_interval_sec || 15);
  const [rampMax, setRampMax] = useState<number>(cfg?.ramp_max_rps || 1000);

  const [spikeBase, setSpikeBase] = useState<number>(cfg?.spike_base_rps || 100);
  const [spikeBaseDur, setSpikeBaseDur] = useState<number>(cfg?.spike_base_duration_sec || 30);
  const [spikePeak, setSpikePeak] = useState<number>(cfg?.spike_peak_rps || 2000);
  const [spikePeakDur, setSpikePeakDur] = useState<number>(cfg?.spike_peak_duration_sec || 15);

  const [hotAgentId, setHotAgentId] = useState<number>(cfg?.hot_agent_id || 100);
  const [hotAgentPct, setHotAgentPct] = useState<number>(cfg?.hot_agent_percentage || 90);

  const [dupPct, setDupPct] = useState<number>(cfg?.duplicate_percentage || 50);
  const [conflictPct, setConflictPct] = useState<number>(cfg?.conflict_percentage || 0);
  const [dirty, setDirty] = useState(false);
  const [applying, setApplying] = useState(false);

  useEffect(() => {
    if (!dirty && cfg) {
      setMode(cfg.mode);
      setTargetRps(cfg.target_rps);
      setMaxConc(cfg.max_concurrency);
      setTimeoutSec(cfg.request_timeout_sec);
      setDurationSec(cfg.duration_sec);
      setRampStart(cfg.ramp_start_rps);
      setRampStep(cfg.ramp_step_rps);
      setRampInterval(cfg.ramp_step_interval_sec);
      setRampMax(cfg.ramp_max_rps);
      setSpikeBase(cfg.spike_base_rps);
      setSpikeBaseDur(cfg.spike_base_duration_sec);
      setSpikePeak(cfg.spike_peak_rps);
      setSpikePeakDur(cfg.spike_peak_duration_sec);
      setHotAgentId(cfg.hot_agent_id);
      setHotAgentPct(cfg.hot_agent_percentage);
      setDupPct(cfg.duplicate_percentage);
      setConflictPct(cfg.conflict_percentage);
    }
  }, [cfg, dirty]);

  const applyConfig = async (overrideRps?: number) => {
    setApplying(true);
    try {
      const rpsVal = overrideRps ?? targetRps;
      await controlApi.updateLoadConfig({
        mode,
        target_rps: rpsVal,
        max_concurrency: maxConc,
        request_timeout_sec: timeoutSec,
        duration_sec: durationSec,
        ramp_start_rps: rampStart,
        ramp_step_rps: rampStep,
        ramp_step_interval_sec: rampInterval,
        ramp_max_rps: rampMax,
        spike_base_rps: spikeBase,
        spike_base_duration_sec: spikeBaseDur,
        spike_peak_rps: spikePeak,
        spike_peak_duration_sec: spikePeakDur,
        hot_agent_id: hotAgentId,
        hot_agent_percentage: hotAgentPct,
        duplicate_percentage: dupPct,
        conflict_percentage: conflictPct,
      });
      setDirty(false);
      onNotice(`Applied live load configuration (${mode.toUpperCase()}, ${rpsVal} RPS)`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(false);
    }
  };

  return (
    <SectionCard
      id="section-b"
      code="SEC-B"
      title="Open-Loop Load Generator"
      subtitle="Monotonic arrival scheduler via HAProxy (distinguishes requested vs dispatched vs completed vs committed writes)"
      rightSlot={
        <div className="flex items-center gap-2">
          <span className="text-[11px] font-mono text-slate-400">
            Target: {load.target_url}
          </span>
          <StatusBadge label={load.status} />
        </div>
      }
    >
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        {/* Live Numerical Metrics (8 cols) */}
        <div className="xl:col-span-8 space-y-3">
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
            <MetricCell
              label="1. Configured Target"
              value={`${fmtNum(load.configured_target_rps, 1)} RPS`}
              subValue="Requested rate"
              highlight="active"
            />
            <MetricCell
              label="2. Actual Dispatched"
              value={`${fmtNum(load.actual_dispatched_rps, 1)} RPS`}
              subValue={`Tot: ${fmtNum(load.total_dispatched)}`}
            />
            <MetricCell
              label="3. Completed Total"
              value={`${fmtNum(load.completed_rps, 1)} RPS`}
              subValue={`Tot: ${fmtNum(load.total_completed)}`}
            />
            <MetricCell
              label="4a. Successful (2xx)"
              value={`${fmtNum(load.successful_rps, 1)} RPS`}
              subValue={`200 Replay: ${fmtNum(load.total_idempotent_replays)}`}
              highlight="healthy"
            />
            <MetricCell
              label="4b. Committed (201)"
              value={`${fmtNum(load.committed_writes_rps, 1)} RPS`}
              subValue={`DB Commits: ${fmtNum(load.total_committed_writes)}`}
              highlight="healthy"
            />
            <MetricCell
              label="Failed + Dropped"
              value={`${fmtNum(load.failed_rps, 1)} RPS`}
              subValue={`Drop: ${fmtNum(load.dropped_scheduled_rps, 1)}/s`}
              highlight={
                load.failed_rps > 0 || load.dropped_scheduled_rps > 0
                  ? 'failed'
                  : undefined
              }
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2">
            <MetricCell
              label="Total Scheduled"
              value={fmtNum(load.total_scheduled)}
              subValue={`Dropped: ${fmtNum(load.total_dropped_scheduled)}`}
            />
            <MetricCell
              label="HTTP 2xx"
              value={fmtNum(load.http_2xx)}
              highlight="healthy"
            />
            <MetricCell
              label="HTTP 4xx"
              value={fmtNum(load.http_4xx)}
              highlight={load.http_4xx > 0 ? 'degraded' : undefined}
            />
            <MetricCell
              label="HTTP 5xx"
              value={fmtNum(load.http_5xx)}
              highlight={load.http_5xx > 0 ? 'failed' : undefined}
            />
            <MetricCell
              label="Timeouts"
              value={fmtNum(load.total_timeouts)}
              highlight={load.total_timeouts > 0 ? 'failed' : undefined}
            />
            <MetricCell
              label="Conn Errors"
              value={fmtNum(load.connection_errors)}
              highlight={load.connection_errors > 0 ? 'failed' : undefined}
            />
            <MetricCell
              label="Error %"
              value={`${fmtNum(load.error_percentage, 2)}%`}
              highlight={load.error_percentage > 0 ? 'failed' : 'healthy'}
            />
          </div>

          {/* End-to-End Rolling 30s Latencies + Generator Self-Resource Check */}
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2">
            <MetricCell label="Avg Latency" value={`${fmtNum(lat.avg_ms, 2)} ms`} />
            <MetricCell label="P50 Latency" value={`${fmtNum(lat.p50_ms, 2)} ms`} />
            <MetricCell
              label="P95 Latency"
              value={`${fmtNum(lat.p95_ms, 2)} ms`}
              highlight={lat.p95_ms > 250 ? 'degraded' : undefined}
            />
            <MetricCell
              label="P99 Latency"
              value={`${fmtNum(lat.p99_ms, 2)} ms`}
              highlight={lat.p99_ms > 500 ? 'failed' : undefined}
            />
            <MetricCell label="Max Latency" value={`${fmtNum(lat.max_ms, 2)} ms`} />
            <MetricCell
              label="Gen CPU"
              value={`${fmtNum(load.generator_cpu_pct, 1)}%`}
              subValue="Process CPU"
              highlight={load.generator_cpu_pct >= 85 ? 'degraded' : undefined}
            />
            <MetricCell
              label="Gen Memory"
              value={`${fmtNum(load.generator_memory_mib, 1)} MiB`}
              subValue="VmRSS"
            />
            <MetricCell
              label="Scheduler Lag"
              value={`${fmtNum(load.scheduler_lag_ms, 2)} ms`}
              subValue={`Peak: ${fmtNum(load.max_scheduler_lag_ms, 1)} ms`}
              highlight={load.scheduler_lag_ms > 20 ? 'degraded' : undefined}
            />
          </div>

          <div className="bg-[#0a0f18] border border-slate-800 rounded p-2.5 grid grid-cols-1 md:grid-cols-2 gap-3">
            <UtilizationBar
              percent={load.connection_pool_utilization_pct}
              label={`In-Flight Concurrency / aiohttp Pool (Queue: ${load.queue_depth})`}
              rightText={`${load.in_flight_requests} / ${load.max_concurrency} (${fmtNum(load.connection_pool_utilization_pct, 1)}%)`}
            />
            <UtilizationBar
              percent={Math.min(100, load.generator_cpu_pct)}
              label="Generator Self CPU Saturation Check"
              rightText={`${fmtNum(load.generator_cpu_pct, 1)}%`}
            />
          </div>
        </div>

        {/* Live Editable Runtime Configuration (4 cols) */}
        <div className="xl:col-span-4 bg-[#0a0f18] border border-slate-800 rounded p-3 space-y-3">
          <div className="flex items-center justify-between border-b border-slate-800 pb-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-200">
              <Sliders className="w-3.5 h-3.5 text-blue-400" />
              Hot Runtime Configuration
            </div>
            <span className="text-[10px] font-mono text-slate-500">
              Max Safe: {fmtNum(load.safety_ceilings?.max_safe_rps)} RPS
            </span>
          </div>

          {/* Traffic Presets */}
          <div>
            <div className="text-[10px] uppercase tracking-wider text-slate-400 mb-1">
              Quick RPS Presets (Hot-Apply)
            </div>
            <div className="flex flex-wrap gap-1">
              {PRESETS.map((p) => (
                <button
                  key={p}
                  onClick={() => {
                    setTargetRps(p);
                    applyConfig(p);
                  }}
                  className={`px-2 py-0.5 rounded text-[11px] font-mono border ${
                    Math.round(targetRps) === p
                      ? 'bg-blue-700 border-blue-500 text-white font-bold'
                      : 'bg-[#111927] border-slate-700 text-slate-300 hover:border-slate-500'
                  }`}
                >
                  {p >= 1000 ? `${p / 1000}k` : p}
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <label className="col-span-2 text-slate-400">
              Traffic Generation Mode
              <select
                value={mode}
                onChange={(e) => {
                  setMode(e.target.value as LoadMode);
                  setDirty(true);
                }}
                className="mt-1 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-xs text-slate-100"
              >
                <option value="constant">MODE 1 — Constant Traffic</option>
                <option value="ramp_up">MODE 2 — Ramp Up</option>
                <option value="spike">MODE 3 — Spike Traffic</option>
                <option value="hot_agent">MODE 4 — Hot Agent Skew</option>
                <option value="duplicate">MODE 5 — Duplicate Requests (Idempotency)</option>
              </select>
            </label>

            <label className="text-slate-400">
              Custom Target RPS
              <input
                type="number"
                min={1}
                max={load.safety_ceilings?.max_safe_rps || 10000}
                value={targetRps}
                onChange={(e) => {
                  setTargetRps(Number(e.target.value));
                  setDirty(true);
                }}
                className="mt-1 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
              />
            </label>

            <label className="text-slate-400">
              Max Concurrency
              <input
                type="number"
                min={1}
                max={load.safety_ceilings?.max_safe_concurrency || 2000}
                value={maxConc}
                onChange={(e) => {
                  setMaxConc(Number(e.target.value));
                  setDirty(true);
                }}
                className="mt-1 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
              />
            </label>

            <label className="text-slate-400">
              Timeout (sec)
              <input
                type="number"
                step="0.5"
                min={0.5}
                max={60}
                value={timeoutSec}
                onChange={(e) => {
                  setTimeoutSec(Number(e.target.value));
                  setDirty(true);
                }}
                className="mt-1 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
              />
            </label>

            <label className="text-slate-400">
              Duration (0 = cont.)
              <input
                type="number"
                min={0}
                max={3600}
                value={durationSec}
                onChange={(e) => {
                  setDurationSec(Number(e.target.value));
                  setDirty(true);
                }}
                className="mt-1 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
              />
            </label>
          </div>

          {/* Mode-Specific Controls */}
          {mode === 'ramp_up' && (
            <div className="grid grid-cols-2 gap-2 text-[11px] pt-1 border-t border-slate-800">
              <label className="text-slate-400">
                Start RPS
                <input
                  type="number"
                  value={rampStart}
                  onChange={(e) => {
                    setRampStart(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Step +RPS
                <input
                  type="number"
                  value={rampStep}
                  onChange={(e) => {
                    setRampStep(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Every (sec)
                <input
                  type="number"
                  value={rampInterval}
                  onChange={(e) => {
                    setRampInterval(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Max RPS
                <input
                  type="number"
                  value={rampMax}
                  onChange={(e) => {
                    setRampMax(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
            </div>
          )}

          {mode === 'spike' && (
            <div className="grid grid-cols-2 gap-2 text-[11px] pt-1 border-t border-slate-800">
              <label className="text-slate-400">
                Base RPS
                <input
                  type="number"
                  value={spikeBase}
                  onChange={(e) => {
                    setSpikeBase(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Base Dur (s)
                <input
                  type="number"
                  value={spikeBaseDur}
                  onChange={(e) => {
                    setSpikeBaseDur(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Spike Peak RPS
                <input
                  type="number"
                  value={spikePeak}
                  onChange={(e) => {
                    setSpikePeak(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Spike Dur (s)
                <input
                  type="number"
                  value={spikePeakDur}
                  onChange={(e) => {
                    setSpikePeakDur(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
            </div>
          )}

          {mode === 'hot_agent' && (
            <div className="grid grid-cols-2 gap-2 text-[11px] pt-1 border-t border-slate-800">
              <label className="text-slate-400">
                Hot Agent ID
                <input
                  type="number"
                  min={1}
                  max={100000}
                  value={hotAgentId}
                  onChange={(e) => {
                    setHotAgentId(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400">
                Traffic Share (%)
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={hotAgentPct}
                  onChange={(e) => {
                    setHotAgentPct(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
            </div>
          )}

          {mode === 'duplicate' && (
            <div className="grid grid-cols-2 gap-2 text-[11px] pt-1 border-t border-slate-800">
              <label className="text-slate-400">
                Duplicate Replay (%)
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={dupPct}
                  onChange={(e) => {
                    setDupPct(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
              <label className="text-slate-400" title="Mutate rating on duplicate UUID to trigger HTTP 409">
                409 Conflict (%)
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={conflictPct}
                  onChange={(e) => {
                    setConflictPct(Number(e.target.value));
                    setDirty(true);
                  }}
                  className="mt-0.5 w-full bg-[#111927] border border-slate-700 rounded px-2 py-1 font-mono text-slate-100"
                />
              </label>
            </div>
          )}

          <button
            disabled={applying}
            onClick={() => applyConfig()}
            className="w-full py-1.5 rounded text-xs font-semibold bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white inline-flex items-center justify-center gap-1.5"
          >
            <Zap className="w-3.5 h-3.5" />
            {applying ? 'Applying...' : 'Apply Live Configuration'}
          </button>
        </div>
      </div>
    </SectionCard>
  );
};
