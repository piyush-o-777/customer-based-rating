import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpen,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Columns,
  Download,
  Pause,
  Play,
  Trash2,
} from 'lucide-react';
import { controlApi } from '../api';
import type { DashboardState, LogEntry } from '../types';
import { SectionCard, StatusBadge } from './UiPrimitives';

type LogSourceKey =
  | 'load_generator'
  | 'load_balancer'
  | 'api_instances'
  | 'database'
  | 'infrastructure';

const SOURCE_LABELS: Record<LogSourceKey, string> = {
  load_generator: '1. Load Generator',
  load_balancer: '2. HAProxy LB',
  api_instances: '3. FastAPI Replicas',
  database: '4. PostgreSQL',
  infrastructure: '5. Infrastructure Events',
};

const LogPane: React.FC<{
  entries: LogEntry[];
  paused: boolean;
}> = ({ entries, paused }) => {
  const bottomRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!paused && bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: 'auto', block: 'end' });
    }
  }, [entries.length, paused]);

  return (
    <div className="bg-[#070b11] border border-slate-800 rounded h-72 overflow-y-auto p-2 font-mono text-[11px] space-y-1">
      {entries.length === 0 ? (
        <div className="text-slate-500 py-8 text-center">
          No matching log entries in ring buffer.
        </div>
      ) : (
        entries.map((e) => {
          const isErr =
            e.level === 'ERROR' || (e.http_status !== null && e.http_status >= 400);
          return (
            <div
              key={e.id}
              className={`px-2 py-1 rounded border ${
                isErr
                  ? 'bg-rose-950/40 border-rose-900/70 text-rose-200'
                  : 'bg-[#0c121d] border-slate-800/70 text-slate-300'
              }`}
            >
              <span className="text-slate-500 mr-2">
                {e.timestamp.slice(11, 23)}
              </span>
              <span className="text-blue-300 font-semibold mr-2">
                [{e.instance_id}]
              </span>
              <span className="text-amber-300 mr-2">{e.event_type}</span>
              {e.http_method && (
                <span className="text-slate-400 mr-1">{e.http_method}</span>
              )}
              {e.http_status !== null && (
                <span
                  className={`mr-2 font-bold ${
                    e.http_status >= 500
                      ? 'text-rose-400'
                      : e.http_status >= 400
                      ? 'text-amber-400'
                      : 'text-emerald-400'
                  }`}
                >
                  {e.http_status}
                </span>
              )}
              {e.processing_duration_ms !== null && (
                <span className="text-slate-400 mr-2">
                  proc={e.processing_duration_ms}ms
                </span>
              )}
              {e.db_duration_ms !== null && (
                <span className="text-slate-400 mr-2">
                  db={e.db_duration_ms}ms
                </span>
              )}
              {e.request_id && (
                <span className="text-slate-500 mr-2">
                  req={e.request_id.slice(0, 8)}
                </span>
              )}
              {e.error_type && (
                <span className="text-rose-400 font-semibold mr-2">
                  err={e.error_type}
                </span>
              )}
              <span className="text-slate-200">{e.message}</span>
            </div>
          );
        })
      )}
      <div ref={bottomRef} />
    </div>
  );
};

export const SectionGLiveLogsAndLearning: React.FC<{
  state: DashboardState;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ state, onError, onNotice }) => {
  const { logs, instances, learning } = state;

  // Logs state
  const [primaryTab, setPrimaryTab] = useState<LogSourceKey>('api_instances');
  const [secondaryTab, setSecondaryTab] = useState<LogSourceKey>('infrastructure');
  const [splitView, setSplitView] = useState(true);
  const [paused, setPaused] = useState(false);
  const [clearedIds, setClearedIds] = useState<Set<string>>(new Set());

  const [reqSearch, setReqSearch] = useState('');
  const [instFilter, setInstFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [sampleRate, setSampleRate] = useState<number>(logs?.sample_rate ?? 0.05);

  // Learning mode state
  const [stepIdx, setStepIdx] = useState(0);
  const [openFaq, setOpenFaq] = useState<number | null>(0);

  const filterLogs = useMemo(
    () => (source: LogSourceKey): LogEntry[] => {
      const raw = logs?.[source] || [];
      return raw
        .filter((e) => !clearedIds.has(e.id))
        .filter((e) => {
          if (
            errorsOnly &&
            e.level !== 'ERROR' &&
            !(e.http_status !== null && e.http_status >= 400)
          ) {
            return false;
          }
          if (
            reqSearch.trim() &&
            !(e.request_id || '')
              .toLowerCase()
              .includes(reqSearch.trim().toLowerCase()) &&
            !e.message.toLowerCase().includes(reqSearch.trim().toLowerCase())
          ) {
            return false;
          }
          if (instFilter && e.instance_id !== instFilter) {
            return false;
          }
          if (
            statusFilter.trim() &&
            String(e.http_status ?? '') !== statusFilter.trim()
          ) {
            return false;
          }
          return true;
        })
        .slice(-150);
    },
    [logs, clearedIds, errorsOnly, reqSearch, instFilter, statusFilter]
  );

  const primaryEntries = filterLogs(primaryTab);
  const secondaryEntries = filterLogs(secondaryTab);

  const handleClearVisible = () => {
    const next = new Set(clearedIds);
    for (const k of Object.keys(SOURCE_LABELS) as LogSourceKey[]) {
      for (const e of logs?.[k] || []) next.add(e.id);
    }
    setClearedIds(next);
  };

  const handleDownloadLogs = () => {
    const combined = [
      ...(logs.load_generator || []),
      ...(logs.load_balancer || []),
      ...(logs.api_instances || []),
      ...(logs.database || []),
      ...(logs.infrastructure || []),
    ];
    const jsonl = combined.map((l) => JSON.stringify(l)).join('\n');
    const blob = new Blob([jsonl], { type: 'application/x-ndjson' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${state.experiment.id}-logs.jsonl`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleSampleChange = async (rate: number) => {
    setSampleRate(rate);
    try {
      await controlApi.setLogSampling(rate);
      onNotice(`Updated request log sampling rate to ${(rate * 100).toFixed(0)}%`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    }
  };

  const steps = learning?.steps || [];
  const currentStep = steps[stepIdx] || steps[0];

  return (
    <div className="space-y-4">
      {/* SECTION G: Live Sampled & Batched Logs */}
      <SectionCard
        id="section-g"
        code="SEC-G"
        title="Live System Logs (Bounded Ring Buffers & Side-by-Side View)"
        subtitle="Sampled high-rate request logs + 100% preserved errors and infrastructure events"
        rightSlot={
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              onClick={() => setSplitView((s) => !s)}
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs border ${
                splitView
                  ? 'bg-blue-900/70 border-blue-600 text-blue-200'
                  : 'bg-slate-800 border-slate-700 text-slate-300'
              }`}
            >
              <Columns className="w-3.5 h-3.5" />
              {splitView ? 'Dual Side-by-Side' : 'Single Panel'}
            </button>
            <button
              onClick={() => setPaused((p) => !p)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
            >
              {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
              {paused ? 'Resume Scroll' : 'Pause Scroll'}
            </button>
            <button
              onClick={handleClearVisible}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
            >
              <Trash2 className="w-3.5 h-3.5" /> Clear
            </button>
            <button
              onClick={handleDownloadLogs}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
            >
              <Download className="w-3.5 h-3.5" /> Download .jsonl
            </button>
          </div>
        }
      >
        {/* Log Filters & Sampling Controls */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2 mb-3 text-xs font-mono">
          <input
            type="text"
            value={reqSearch}
            onChange={(e) => setReqSearch(e.target.value)}
            placeholder="Search request_id or message..."
            className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
          />
          <select
            value={instFilter}
            onChange={(e) => setInstFilter(e.target.value)}
            className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
          >
            <option value="">All Sources / Instances</option>
            <option value="load-gen">load-gen</option>
            <option value="haproxy">haproxy</option>
            <option value="postgres">postgres</option>
            <option value="control-plane">control-plane</option>
            {instances.map((i) => (
              <option key={i.instance_id} value={i.instance_id}>
                {i.instance_id}
              </option>
            ))}
          </select>
          <input
            type="text"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            placeholder="Filter HTTP status (201, 409, 503)..."
            className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
          />
          <label className="inline-flex items-center gap-2 bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={errorsOnly}
              onChange={(e) => setErrorsOnly(e.target.checked)}
            />
            <span>Errors Only (&ge;400 / Faults)</span>
          </label>
          <div className="flex items-center gap-2 bg-[#090d14] border border-slate-800 rounded px-2.5 py-1">
            <span className="text-slate-400">2xx Sample:</span>
            <select
              value={sampleRate}
              onChange={(e) => handleSampleChange(Number(e.target.value))}
              className="bg-[#111927] border border-slate-700 rounded px-1.5 py-0.5 text-slate-100 flex-1"
            >
              <option value={0.01}>1%</option>
              <option value={0.05}>5%</option>
              <option value={0.2}>20%</option>
              <option value={0.5}>50%</option>
              <option value={1.0}>100%</option>
            </select>
          </div>
        </div>

        {/* Single or Side-by-Side Dual Log Panels */}
        <div
          className={`grid gap-3 ${
            splitView ? 'grid-cols-1 lg:grid-cols-2' : 'grid-cols-1'
          }`}
        >
          <div>
            <div className="flex flex-wrap gap-1 mb-1.5">
              {(Object.keys(SOURCE_LABELS) as LogSourceKey[]).map((k) => (
                <button
                  key={k}
                  onClick={() => setPrimaryTab(k)}
                  className={`px-2 py-1 rounded text-[11px] font-mono border ${
                    primaryTab === k
                      ? 'bg-blue-700 border-blue-500 text-white font-semibold'
                      : 'bg-[#0a0f18] border-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {SOURCE_LABELS[k]}
                </button>
              ))}
            </div>
            <LogPane entries={primaryEntries} paused={paused} />
          </div>

          {splitView && (
            <div>
              <div className="flex flex-wrap gap-1 mb-1.5">
                {(Object.keys(SOURCE_LABELS) as LogSourceKey[]).map((k) => (
                  <button
                    key={k}
                    onClick={() => setSecondaryTab(k)}
                    className={`px-2 py-1 rounded text-[11px] font-mono border ${
                      secondaryTab === k
                        ? 'bg-emerald-800 border-emerald-500 text-white font-semibold'
                        : 'bg-[#0a0f18] border-slate-800 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {SOURCE_LABELS[k]}
                  </button>
                ))}
              </div>
              <LogPane entries={secondaryEntries} paused={paused} />
            </div>
          )}
        </div>
      </SectionCard>

      {/* SECTION 20: Guided Learning Mode & Metric Encyclopedia */}
      <SectionCard
        id="section-learning"
        code="LEARN"
        title="Guided System Design Lab & Metric Encyclopedia"
        subtitle="Deterministic explanations synthesized from live observed infrastructure measurements (no external AI API required)"
        rightSlot={
          steps.length > 0 && (
            <div className="flex items-center gap-1.5">
              <button
                disabled={stepIdx <= 0}
                onClick={() => setStepIdx((i) => Math.max(0, i - 1))}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 disabled:opacity-40 border border-slate-700 text-slate-200"
              >
                <ChevronLeft className="w-3.5 h-3.5" /> Previous
              </button>
              <span className="text-xs font-mono text-slate-300 px-2">
                Lab {stepIdx + 1} / {steps.length}
              </span>
              <button
                disabled={stepIdx >= steps.length - 1}
                onClick={() =>
                  setStepIdx((i) => Math.min(steps.length - 1, i + 1))
                }
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white font-medium"
              >
                Next <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </div>
          )
        }
      >
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
          {/* Guided Experiment Step (7 cols) */}
          {currentStep && (
            <div className="xl:col-span-7 bg-[#0a0f18] border border-slate-800 rounded p-3.5 space-y-2.5 text-xs">
              <div className="flex items-center justify-between border-b border-slate-800 pb-2">
                <div className="flex items-center gap-2">
                  <BookOpen className="w-4 h-4 text-blue-400" />
                  <h3 className="text-sm font-bold text-slate-100">
                    Experiment {currentStep.step}: {currentStep.title}
                  </h3>
                </div>
                <StatusBadge label="LIVE OBSERVATION" tone="active" />
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                <div className="bg-[#0e1522] border border-slate-800/80 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-slate-400 mb-0.5">
                    Objective
                  </div>
                  <div className="text-slate-200">{currentStep.objective}</div>
                </div>
                <div className="bg-[#0e1522] border border-slate-800/80 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-slate-400 mb-0.5">
                    Current Live Architecture
                  </div>
                  <div className="font-mono text-blue-300">
                    {currentStep.current_architecture}
                  </div>
                </div>
                <div className="bg-[#0e1522] border border-slate-800/80 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-slate-400 mb-0.5">
                    Recommended Configuration
                  </div>
                  <div className="font-mono text-slate-200">
                    {currentStep.configuration}
                  </div>
                </div>
                <div className="bg-[#0e1522] border border-slate-800/80 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-blue-300 mb-0.5">
                    Action to Perform
                  </div>
                  <div className="text-slate-100 font-medium">
                    {currentStep.action_to_perform}
                  </div>
                </div>
              </div>

              <div className="bg-[#0e1522] border border-slate-800/80 rounded p-2.5 space-y-1.5">
                <div>
                  <span className="text-[10px] font-mono uppercase text-slate-400">
                    Metrics to Observe:{' '}
                  </span>
                  <span className="font-mono text-slate-200">
                    {currentStep.metrics_to_observe}
                  </span>
                </div>
                <div>
                  <span className="text-[10px] font-mono uppercase text-slate-400">
                    Expected Behavior:{' '}
                  </span>
                  <span className="text-slate-300">
                    {currentStep.expected_behavior}
                  </span>
                </div>
              </div>

              <div className="bg-emerald-950/30 border border-emerald-800/60 rounded p-2.5">
                <div className="text-[10px] font-mono uppercase text-emerald-300 font-bold mb-0.5">
                  Actual Observed Behavior (Measured Live)
                </div>
                <div className="font-mono text-emerald-200">
                  {currentStep.actual_observed_behavior}
                </div>
                <div className="text-slate-300 mt-1.5">
                  {currentStep.explanation}
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                <div className="bg-blue-950/25 border border-blue-900/60 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-blue-300 font-bold mb-0.5">
                    System Design Interview Question
                  </div>
                  <div className="text-slate-200">
                    {currentStep.interview_question}
                  </div>
                </div>
                <div className="bg-[#0e1522] border border-slate-800 rounded p-2.5">
                  <div className="text-[10px] font-mono uppercase text-amber-300 font-bold mb-0.5">
                    Architectural Trade-Offs
                  </div>
                  <div className="text-slate-300">{currentStep.trade_offs}</div>
                </div>
              </div>
            </div>
          )}

          {/* Expandable Metric Encyclopedia (5 cols) */}
          <div className="xl:col-span-5 bg-[#0a0f18] border border-slate-800 rounded p-3 space-y-1.5 max-h-[540px] overflow-y-auto">
            <div className="text-xs font-semibold text-slate-200 pb-1.5 border-b border-slate-800">
              Systems Telemetry Reference (Click to Expand)
            </div>
            {(learning?.encyclopedia || []).map((item, idx) => {
              const isOpen = openFaq === idx;
              return (
                <div
                  key={idx}
                  className="border border-slate-800 rounded bg-[#0e1522] overflow-hidden"
                >
                  <button
                    onClick={() => setOpenFaq(isOpen ? null : idx)}
                    className="w-full px-3 py-2 text-left text-xs font-medium text-slate-200 hover:bg-slate-800/50 flex items-center justify-between gap-2"
                  >
                    <span>{item.question}</span>
                    <ChevronDown
                      className={`w-3.5 h-3.5 text-slate-400 shrink-0 transition-transform ${
                        isOpen ? 'rotate-180' : ''
                      }`}
                    />
                  </button>
                  {isOpen && (
                    <div className="px-3 pb-2.5 pt-1 text-xs text-slate-300 border-t border-slate-800/70 leading-relaxed">
                      {item.answer}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </SectionCard>
    </div>
  );
};
