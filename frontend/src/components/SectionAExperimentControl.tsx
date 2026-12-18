import React, { useState } from 'react';
import {
  AlertOctagon,
  Download,
  Edit3,
  Pause,
  Play,
  RotateCcw,
  Square,
  Trash2,
} from 'lucide-react';
import { controlApi } from '../api';
import type { DashboardState } from '../types';
import {
  MetricCell,
  Modal,
  SectionCard,
  StatusBadge,
  fmtDuration,
  fmtNum,
} from './UiPrimitives';

export const SectionAExperimentControl: React.FC<{
  state: DashboardState;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}> = ({ state, onError, onNotice }) => {
  const { experiment, host } = state;
  const hyp = experiment.bottleneck_hypothesis;

  const [busy, setBusy] = useState(false);
  const [showRename, setShowRename] = useState(false);
  const [nameInput, setNameInput] = useState(experiment.name);
  const [showCleanup, setShowCleanup] = useState(false);
  const [confirmPhrase, setConfirmPhrase] = useState('');

  const runAction = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await fn();
      onNotice(label);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleExport = async () => {
    setBusy(true);
    try {
      const data = await controlApi.exportExperiment(experiment.id);
      const blob = new Blob([JSON.stringify(data, null, 2)], {
        type: 'application/json',
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${experiment.id}-report.json`;
      a.click();
      URL.revokeObjectURL(url);
      onNotice(`Exported ${experiment.id}-report.json`);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SectionCard
      id="section-a"
      code="SEC-A"
      title="Experiment Control & Bottleneck Hypothesis"
      subtitle="Lifecycle controls, allocated quota inventory, and evidence-based saturation diagnosis"
      rightSlot={
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            disabled={busy || experiment.status === 'RUNNING'}
            onClick={() => runAction('Experiment traffic started', () => controlApi.startLoad())}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-emerald-700 hover:bg-emerald-600 disabled:opacity-40 text-white"
          >
            <Play className="w-3.5 h-3.5" /> Start Experiment
          </button>
          <button
            disabled={busy || experiment.status !== 'RUNNING'}
            onClick={() => runAction('Experiment traffic paused', () => controlApi.pauseLoad())}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-amber-700 hover:bg-amber-600 disabled:opacity-40 text-white"
          >
            <Pause className="w-3.5 h-3.5" /> Pause
          </button>
          <button
            disabled={busy || experiment.status !== 'PAUSED'}
            onClick={() => runAction('Experiment traffic resumed', () => controlApi.resumeLoad())}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-blue-700 hover:bg-blue-600 disabled:opacity-40 text-white"
          >
            <Play className="w-3.5 h-3.5" /> Resume
          </button>
          <button
            disabled={busy || !['RUNNING', 'PAUSED'].includes(experiment.status)}
            onClick={() => runAction('Experiment stopped', () => controlApi.stopLoad())}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-slate-700 hover:bg-slate-600 disabled:opacity-40 text-slate-100"
          >
            <Square className="w-3.5 h-3.5" /> Stop
          </button>
          <button
            disabled={busy}
            onClick={() =>
              runAction(
                'Experiment counters reset (PostgreSQL records preserved)',
                () => controlApi.resetCounters()
              )
            }
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
            title="Resets generator & experiment counters without deleting PostgreSQL rows"
          >
            <RotateCcw className="w-3.5 h-3.5" /> Reset Counters
          </button>
          <button
            disabled={busy}
            onClick={() =>
              runAction(
                'EMERGENCY STOP executed — all generated load halted',
                () => controlApi.emergencyStop()
              )
            }
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-bold bg-rose-700 hover:bg-rose-600 text-white border border-rose-500"
          >
            <AlertOctagon className="w-3.5 h-3.5" /> Emergency Stop
          </button>
          <button
            disabled={busy}
            onClick={handleExport}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200"
          >
            <Download className="w-3.5 h-3.5" /> Export Results
          </button>
          <button
            disabled={busy}
            onClick={() => {
              setConfirmPhrase('');
              setShowCleanup(true);
            }}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded text-xs font-medium bg-rose-950/80 hover:bg-rose-900 border border-rose-800 text-rose-200"
          >
            <Trash2 className="w-3.5 h-3.5" /> DB Cleanup
          </button>
        </div>
      }
    >
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 xl:grid-cols-9 gap-2.5">
        <MetricCell label="Experiment ID" value={experiment.id} />
        <MetricCell
          label="Experiment Name"
          value={
            <span className="inline-flex items-center gap-1 truncate max-w-full">
              <span className="truncate" title={experiment.name}>
                {experiment.name}
              </span>
              <button
                onClick={() => {
                  setNameInput(experiment.name);
                  setShowRename(true);
                }}
                className="text-slate-400 hover:text-blue-300 shrink-0"
                title="Rename experiment"
              >
                <Edit3 className="w-3 h-3" />
              </button>
            </span>
          }
        />
        <MetricCell
          label="Current Status"
          value={<StatusBadge label={experiment.status} />}
        />
        <MetricCell
          label="Running Duration"
          value={fmtDuration(experiment.duration_sec)}
          subValue={`${fmtNum(experiment.duration_sec, 1)}s`}
        />
        <MetricCell
          label="Healthy Instances"
          value={`${experiment.healthy_instances} / ${experiment.total_api_instances}`}
          subValue={`Ceiling: ${experiment.max_api_replicas}`}
          highlight={experiment.healthy_instances > 0 ? 'healthy' : 'failed'}
        />
        <MetricCell
          label="Running Containers"
          value={`${experiment.running_containers} / ${experiment.total_containers}`}
          subValue="Lab stack total"
        />
        <MetricCell
          label="Allocated App CPU"
          value={`${fmtNum(experiment.allocated_app_cpu, 2)} vCPU`}
          subValue={`Host: ${host.logical_cpus} logical CPUs`}
          highlight={host.cpu_overcommitted ? 'degraded' : undefined}
        />
        <MetricCell
          label="Allocated App RAM"
          value={`${fmtNum(experiment.allocated_app_memory_mib, 0)} MiB`}
          subValue={`Host avail: ${fmtNum(host.available_memory_mib, 0)} MiB`}
        />
        <MetricCell
          label="Load Mode"
          value={experiment.load_mode.toUpperCase()}
          highlight="active"
        />
      </div>

      {hyp && (
        <div className="mt-3 bg-[#0a0f18] border border-slate-800 rounded p-3">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
            <div className="text-xs font-mono">
              <span className="text-slate-400 uppercase tracking-wider mr-2">
                Current Bottleneck Hypothesis:
              </span>
              <span className="font-bold text-blue-300">{hyp.constrained_by}</span>
            </div>
            <StatusBadge
              label={`CONFIDENCE: ${hyp.confidence}`}
              tone={
                hyp.confidence === 'HIGH'
                  ? 'degraded'
                  : hyp.confidence === 'LOW'
                  ? 'healthy'
                  : 'offline'
              }
            />
          </div>
          <p className="text-xs text-slate-300 mb-2">{hyp.explanation}</p>
          {hyp.evidence && hyp.evidence.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {hyp.evidence.map((ev, idx) => (
                <span
                  key={idx}
                  className="text-[11px] font-mono bg-[#111927] border border-slate-800 text-slate-300 px-2 py-0.5 rounded"
                >
                  {ev}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {showRename && (
        <Modal title="Rename Current Experiment" onClose={() => setShowRename(false)}>
          <div className="space-y-3">
            <label className="block text-xs text-slate-300">
              Experiment Name
              <input
                type="text"
                value={nameInput}
                onChange={(e) => setNameInput(e.target.value)}
                className="mt-1 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 text-xs font-mono text-slate-100"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setShowRename(false)}
                className="px-3 py-1.5 rounded text-xs bg-slate-800 text-slate-300"
              >
                Cancel
              </button>
              <button
                onClick={async () => {
                  await runAction('Experiment renamed', () =>
                    controlApi.renameExperiment(nameInput, false)
                  );
                  setShowRename(false);
                }}
                className="px-3 py-1.5 rounded text-xs bg-blue-600 hover:bg-blue-500 text-white font-medium"
              >
                Save Name
              </button>
            </div>
          </div>
        </Modal>
      )}

      {showCleanup && (
        <Modal
          title="Confirm PostgreSQL Ratings Table Cleanup"
          onClose={() => setShowCleanup(false)}
        >
          <div className="space-y-3 text-xs">
            <p className="text-rose-300 bg-rose-950/50 border border-rose-800 rounded p-2.5">
              This action executes <code className="font-mono">TRUNCATE TABLE ratings RESTART IDENTITY</code>{' '}
              in PostgreSQL and permanently deletes all stored rating rows. Resetting experiment counters does NOT require this action.
            </p>
            <label className="block text-slate-300">
              Type <code className="font-mono text-rose-300 font-bold">DELETE_ALL_RATINGS</code> to confirm:
              <input
                type="text"
                value={confirmPhrase}
                onChange={(e) => setConfirmPhrase(e.target.value)}
                placeholder="DELETE_ALL_RATINGS"
                className="mt-1.5 w-full bg-[#090d14] border border-slate-700 rounded px-2.5 py-1.5 font-mono text-slate-100"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setShowCleanup(false)}
                className="px-3 py-1.5 rounded bg-slate-800 text-slate-300"
              >
                Cancel
              </button>
              <button
                disabled={confirmPhrase !== 'DELETE_ALL_RATINGS' || busy}
                onClick={async () => {
                  await runAction('PostgreSQL ratings table truncated', () =>
                    controlApi.cleanupDatabase(confirmPhrase)
                  );
                  setShowCleanup(false);
                }}
                className="px-3 py-1.5 rounded bg-rose-700 hover:bg-rose-600 disabled:opacity-40 text-white font-semibold"
              >
                Truncate Ratings Table
              </button>
            </div>
          </div>
        </Modal>
      )}
    </SectionCard>
  );
};
