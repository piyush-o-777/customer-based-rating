import React, { useEffect, useState } from 'react';
import { controlApi } from './api';
import { HostResourceStrip } from './components/HostResourceStrip';
import { SectionAExperimentControl } from './components/SectionAExperimentControl';
import { SectionBLoadGenerator } from './components/SectionBLoadGenerator';
import { SectionCLiveArchitecture } from './components/SectionCLiveArchitecture';
import { SectionDInstances } from './components/SectionDInstances';
import { SectionEDatabaseAndComparison } from './components/SectionEDatabaseAndComparison';
import { SectionFRecordExplorer } from './components/SectionFRecordExplorer';
import { SectionGLiveLogsAndLearning } from './components/SectionGLiveLogsAndLearning';
import type { DashboardState } from './types';

export const App: React.FC = () => {
  const [state, setState] = useState<DashboardState | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [noticeBanner, setNoticeBanner] = useState<string | null>(null);

  useEffect(() => {
    controlApi
      .getMetrics()
      .then((initial) => setState(initial))
      .catch((err) => setErrorBanner(String(err)));

    let es: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      es = new EventSource('/control/stream');
      es.onopen = () => setSseConnected(true);
      es.addEventListener('telemetry', (evt) => {
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as DashboardState;
          setState(parsed);
          setSseConnected(true);
        } catch {
          // ignore malformed frame
        }
      });
      es.onerror = () => {
        setSseConnected(false);
        es?.close();
        reconnectTimer = setTimeout(connect, 2000);
      };
    };

    connect();
    return () => {
      if (reconnectTimer) clearTimeout(reconnectTimer);
      es?.close();
    };
  }, []);

  const showNotice = (msg: string) => {
    setNoticeBanner(msg);
    setErrorBanner(null);
    setTimeout(() => {
      setNoticeBanner((curr) => (curr === msg ? null : curr));
    }, 5000);
  };

  const showError = (msg: string) => {
    setErrorBanner(msg);
  };

  if (!state || !state.experiment) {
    return (
      <div className="min-h-screen bg-[#090d14] text-slate-200 flex items-center justify-center p-6 font-mono text-sm">
        <div className="bg-[#0e141f] border border-slate-800 rounded-md p-6 max-w-md text-center space-y-2">
          <div className="text-blue-400 font-bold">
            Connecting to System Design Lab Control Plane...
          </div>
          <div className="text-xs text-slate-400">
            Waiting for initial telemetry snapshot from /control/metrics
          </div>
          {errorBanner && (
            <div className="text-xs text-rose-400 bg-rose-950/50 border border-rose-800 rounded p-2 mt-2">
              {errorBanner}
            </div>
          )}
        </div>
      </div>
    );
  }

  const appMemUsageSum = state.instances
    .filter((i) => i.running)
    .reduce((acc, i) => acc + (i.memory_usage_mib || 0), 0);

  return (
    <div className="min-h-screen bg-[#090d14] text-slate-200">
      <main className="max-w-[1680px] mx-auto px-3 sm:px-5 py-3 space-y-3.5">
        <HostResourceStrip
          host={state.host}
          anomalies={state.diagnostics?.anomalies || []}
          sseConnected={sseConnected}
          lastTimestamp={state.timestamp}
        />

        {errorBanner && (
          <div className="bg-rose-950/80 border border-rose-700 text-rose-200 px-3 py-2 rounded text-xs font-mono flex items-center justify-between">
            <span>Operation Error: {errorBanner}</span>
            <button
              onClick={() => setErrorBanner(null)}
              className="text-rose-300 hover:text-white underline ml-3"
            >
              Dismiss
            </button>
          </div>
        )}

        {noticeBanner && (
          <div className="bg-blue-950/80 border border-blue-700 text-blue-200 px-3 py-1.5 rounded text-xs font-mono">
            {noticeBanner}
          </div>
        )}

        <SectionAExperimentControl
          state={state}
          onError={showError}
          onNotice={showNotice}
        />

        <SectionBLoadGenerator
          load={state.load_generator}
          onError={showError}
          onNotice={showNotice}
        />

        <SectionCLiveArchitecture state={state} />

        <SectionDInstances
          instances={state.instances}
          maxReplicas={state.experiment.max_api_replicas}
          database={state.database}
          onError={showError}
          onNotice={showNotice}
        />

        <SectionEDatabaseAndComparison
          database={state.database}
          comparison={state.comparison}
          appMemorySumMib={appMemUsageSum}
          onError={showError}
          onNotice={showNotice}
        />

        <SectionFRecordExplorer
          instances={state.instances}
          lastTrace={state.last_single_trace}
          onError={showError}
          onNotice={showNotice}
        />

        <SectionGLiveLogsAndLearning
          state={state}
          onError={showError}
          onNotice={showNotice}
        />
      </main>
    </div>
  );
};
