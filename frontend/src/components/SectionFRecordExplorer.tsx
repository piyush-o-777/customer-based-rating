import React, { useCallback, useEffect, useState } from 'react';
import { Eye, Pause, Play, RefreshCw, Send } from 'lucide-react';
import { controlApi } from '../api';
import type {
  ApiInstanceTelemetry,
  RatingRecord,
  SingleRequestTrace,
} from '../types';
import { Modal, SectionCard, StatusBadge, fmtNum } from './UiPrimitives';

export const SectionFRecordExplorer: React.FC<{
  instances: ApiInstanceTelemetry[];
  lastTrace: SingleRequestTrace | null;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ instances, lastTrace, onError, onNotice }) => {
  const [records, setRecords] = useState<RatingRecord[]>([]);
  const [dbAvail, setDbAvail] = useState(true);
  const [dbReason, setDbReason] = useState('');
  const [paused, setPaused] = useState(false);
  const [loading, setLoading] = useState(false);

  const [reqFilter, setReqFilter] = useState('');
  const [agentFilter, setAgentFilter] = useState('');
  const [instFilter, setInstFilter] = useState('');

  const [selectedRecord, setSelectedRecord] = useState<RatingRecord | null>(null);
  const [trace, setTrace] = useState<SingleRequestTrace | null>(lastTrace);
  const [tracing, setTracing] = useState(false);

  useEffect(() => {
    if (lastTrace && !trace) {
      setTrace(lastTrace);
    }
  }, [lastTrace, trace]);

  const fetchRecords = useCallback(async () => {
    setLoading(true);
    try {
      const res = await controlApi.getRecords({
        limit: 50,
        request_id: reqFilter,
        agent_id: agentFilter,
        instance_id: instFilter,
      });
      setDbAvail(res.available);
      setDbReason(res.reason || '');
      if (res.available) {
        setRecords(res.records);
      }
    } catch (err) {
      setDbAvail(false);
      setDbReason(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [reqFilter, agentFilter, instFilter]);

  useEffect(() => {
    fetchRecords();
  }, [fetchRecords]);

  useEffect(() => {
    if (paused) return;
    const timer = setInterval(fetchRecords, 2000);
    return () => clearInterval(timer);
  }, [paused, fetchRecords]);

  const handleGenerateSingle = async () => {
    setTracing(true);
    try {
      const res = await controlApi.traceSingleRequest();
      setTrace(res);
      await fetchRecords();
      onNotice(
        `Single request ${res.request_id.slice(0, 8)}... committed via ${
          res.handled_by_instance
        } (${fmtNum(res.total_lifecycle_ms, 2)} ms)`
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setTracing(false);
    }
  };

  return (
    <SectionCard
      id="section-f"
      code="SEC-F"
      title="Record Explorer & 9-Stage Single Request Lifecycle Tracer"
      subtitle="Inspect recent 50 committed PostgreSQL records and trace one end-to-end request across HAProxy, FastAPI, asyncpg, and WAL commit"
      rightSlot={
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            disabled={tracing}
            onClick={handleGenerateSingle}
            className="inline-flex items-center gap-1.5 px-3 py-1 rounded text-xs font-semibold bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white"
          >
            <Send className="w-3.5 h-3.5" />
            {tracing ? 'Tracing...' : 'Generate Single Request'}
          </button>
          <button
            onClick={() => setPaused((p) => !p)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
          >
            {paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
            {paused ? 'Resume Live' : 'Pause Live'}
          </button>
          <button
            disabled={loading}
            onClick={fetchRecords}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
          >
            <RefreshCw className="w-3.5 h-3.5" /> Refresh
          </button>
        </div>
      }
    >
      {/* 9-Stage Single Request Lifecycle Breakdown */}
      {trace && (
        <div className="mb-4 bg-[#0a0f18] border border-blue-900/70 rounded p-3 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-mono">
              <span className="font-bold text-blue-300">
                SINGLE REQUEST LIFECYCLE TRACE
              </span>{' '}
              <span className="text-slate-400">
                | Correlation: {trace.correlation_id} | Request UUID: {trace.request_id} | Handled By:{' '}
              </span>
              <span className="text-emerald-300 font-semibold">
                {trace.handled_by_instance}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <StatusBadge
                label={
                  trace.verified_in_postgres
                    ? `HTTP ${trace.http_status} • DB VERIFIED`
                    : `HTTP ${trace.http_status ?? 'ERR'} • UNVERIFIED`
                }
                tone={trace.verified_in_postgres ? 'healthy' : 'failed'}
              />
              <span className="text-xs font-mono font-bold text-slate-100 tabular-nums">
                Total: {fmtNum(trace.total_lifecycle_ms, 2)} ms
              </span>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-[11px] font-mono tabular-nums border-collapse">
              <thead>
                <tr className="bg-[#121a28] text-slate-300 text-left border-b border-slate-800">
                  <th className="py-1 px-2">#</th>
                  <th className="py-1 px-2">Lifecycle Stage</th>
                  <th className="py-1 px-2">Status</th>
                  <th className="py-1 px-2">Measured Timing</th>
                  <th className="py-1 px-2">UTC Timestamp</th>
                  <th className="py-1 px-2">Stage Evidence</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {trace.stages.map((s) => (
                  <tr key={s.stage} className="hover:bg-slate-900/50">
                    <td className="py-1 px-2 text-slate-500">{s.stage}</td>
                    <td className="py-1 px-2 text-slate-200 font-semibold">
                      {s.name}
                    </td>
                    <td className="py-1 px-2">
                      <StatusBadge label={s.status} />
                    </td>
                    <td className="py-1 px-2 text-blue-300">
                      {fmtNum(s.duration_ms, 3)} ms
                    </td>
                    <td className="py-1 px-2 text-slate-400">
                      {s.timestamp ? s.timestamp.slice(11, 23) : 'N/A'}
                    </td>
                    <td className="py-1 px-2 text-slate-400 truncate max-w-md">
                      {s.detail}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Search & Filter Controls */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 mb-3 text-xs font-mono">
        <input
          type="text"
          value={reqFilter}
          onChange={(e) => setReqFilter(e.target.value)}
          placeholder="Search by request_id (UUID or prefix)..."
          className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
        />
        <input
          type="number"
          value={agentFilter}
          onChange={(e) => setAgentFilter(e.target.value)}
          placeholder="Filter by agent_id (e.g. 100)..."
          className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
        />
        <select
          value={instFilter}
          onChange={(e) => setInstFilter(e.target.value)}
          className="bg-[#090d14] border border-slate-800 rounded px-2.5 py-1.5 text-slate-200"
        >
          <option value="">All Application Instances</option>
          {instances.map((i) => (
            <option key={i.instance_id} value={i.instance_id}>
              {i.instance_id}
            </option>
          ))}
        </select>
      </div>

      {!dbAvail && (
        <div className="mb-2 text-xs font-mono text-rose-300 bg-rose-950/50 border border-rose-800 rounded p-2">
          PostgreSQL query unavailable: {dbReason}
        </div>
      )}

      {/* Recent 50 Committed Records Table */}
      <div className="overflow-x-auto max-h-80 overflow-y-auto border border-slate-800 rounded">
        <table className="w-full text-xs font-mono tabular-nums border-collapse">
          <thead className="sticky top-0 bg-[#121a28] text-slate-300 border-b border-slate-800 text-left">
            <tr>
              <th className="py-1.5 px-3">Record ID</th>
              <th className="py-1.5 px-3">Request ID</th>
              <th className="py-1.5 px-3">Customer ID</th>
              <th className="py-1.5 px-3">Agent ID</th>
              <th className="py-1.5 px-3">Rating</th>
              <th className="py-1.5 px-3">Instance</th>
              <th className="py-1.5 px-3">Created Timestamp (UTC)</th>
              <th className="py-1.5 px-3">Inspect</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60 bg-[#0a0f18]">
            {records.length === 0 ? (
              <tr>
                <td colSpan={8} className="py-4 px-3 text-center text-slate-500">
                  No committed rating records match the current filter. Click "Generate Single Request" or "Start Experiment".
                </td>
              </tr>
            ) : (
              records.map((r) => (
                <tr key={r.id} className="hover:bg-slate-900/60">
                  <td className="py-1 px-3 text-slate-300">#{r.id}</td>
                  <td className="py-1 px-3 text-slate-400">{r.request_id}</td>
                  <td className="py-1 px-3 text-slate-200">{r.customer_id}</td>
                  <td className="py-1 px-3 text-blue-300">{r.agent_id}</td>
                  <td className="py-1 px-3 text-emerald-300 font-bold">{r.rating} / 5</td>
                  <td className="py-1 px-3 text-slate-200">{r.instance_id}</td>
                  <td className="py-1 px-3 text-slate-400">
                    {r.created_at.replace('T', ' ').slice(0, 23)}
                  </td>
                  <td className="py-1 px-3">
                    <button
                      onClick={() => setSelectedRecord(r)}
                      className="text-blue-400 hover:text-blue-300 inline-flex items-center gap-1"
                    >
                      <Eye className="w-3.5 h-3.5" /> View
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {selectedRecord && (
        <Modal
          title={`Committed PostgreSQL Record #${selectedRecord.id}`}
          onClose={() => setSelectedRecord(null)}
        >
          <pre className="text-xs font-mono text-slate-200 bg-[#090d14] border border-slate-800 rounded p-3 overflow-x-auto">
            {JSON.stringify(selectedRecord, null, 2)}
          </pre>
        </Modal>
      )}
    </SectionCard>
  );
};
