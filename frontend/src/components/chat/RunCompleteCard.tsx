import { useTranslation } from 'react-i18next';
import { lazy, memo, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { LayoutDashboard, Code2, FileText, Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { runCardFields } from "@/lib/runCards";
import { AgentAvatar } from "./AgentAvatar";
import { MetricsCard } from "./MetricsCard";
import { PineScriptViewer } from "./PineScriptViewer";
import type { AgentMessage } from "@/types/agent";

const MiniEquityChart = lazy(() =>
  import("@/components/charts/MiniEquityChart").then((module) => ({
    default: module.MiniEquityChart,
  })),
);

function MiniEquityChartSkeleton() {
  return <div className="h-20 rounded-lg bg-muted/40 animate-pulse" />;
}

const previews = new Map<string, ReturnType<typeof api.getRunPreview>>();

interface Props {
  msg: AgentMessage;
}

export const RunCompleteCard = memo(function RunCompleteCard({ msg }: Props) {
  return <RunPreview key={msg.runId ?? msg.id} msg={msg} />;
});

function RunPreview({ msg }: Props) {
  const { t } = useTranslation();
  const [curve, setCurve] = useState(msg.equityCurve);
  const [curveLoading, setCurveLoading] = useState(!msg.equityCurve && Boolean(msg.runId));
  const [pineCode, setPineCode] = useState<string | null>(null);
  const [pineLoading, setPineLoading] = useState(false);
  const [showPine, setShowPine] = useState(false);
  const [pineExists, setPineExists] = useState(false);
  const card = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const id = msg.runId;
    if (!id || curve || !card.current) return;
    let cancelled = false;
    const load = () => {
      const request = previews.get(id) ?? api.getRunPreview(id).finally(() => previews.delete(id));
      previews.set(id, request);
      request.then(r => {
        if (cancelled) return;
        setCurve(runCardFields(r)?.equityCurve ?? []);
        setPineExists(Boolean(r.pine_exists));
      }).catch(() => {}).finally(() => {
        if (!cancelled) setCurveLoading(false);
      });
    };
    const observer = typeof IntersectionObserver === "undefined" ? null : new IntersectionObserver(entries => {
      if (!cancelled && entries.some(e => e.isIntersecting)) {
        observer?.disconnect();
        load();
      }
    });
    if (observer) observer.observe(card.current);
    else load();
    return () => { cancelled = true; observer?.disconnect(); };
  }, [msg.runId, curve]);

  const handlePineClick = useCallback(async () => {
    if (pineCode) {
      setShowPine(true);
      return;
    }
    if (!msg.runId) return;
    setPineLoading(true);
    try {
      const r = await api.getRunPine(msg.runId);
      if (r.exists && r.content) {
        setPineCode(r.content);
        setPineExists(true);
        setShowPine(true);
      }
    } catch { /* ignore */ }
    finally { setPineLoading(false); }
  }, [pineCode, msg.runId]);

  return (
    <div ref={card} className="flex gap-3">
      <AgentAvatar />
      <div className="flex-1 min-w-0 space-y-2">
        {msg.metrics && Object.keys(msg.metrics).length > 0 && (
          <MetricsCard metrics={msg.metrics} compact />
        )}
        {curveLoading ? (
          <MiniEquityChartSkeleton />
        ) : curve && curve.length > 1 ? (
          <Suspense fallback={<MiniEquityChartSkeleton />}>
            <MiniEquityChart data={curve} height={80} />
          </Suspense>
        ) : null}
        <div className="flex items-center gap-3 flex-wrap">
          {msg.runId && (
            <Link
              to={`/runs/${encodeURIComponent(msg.runId)}?view=dashboard`}
              className="text-sm text-primary hover:underline inline-flex items-center gap-1.5 font-medium"
            >
              <LayoutDashboard className="h-3.5 w-3.5" />
              {t("runComplete.fullReport")}
            </Link>
          )}
          {(msg.pineExists || pineExists) && (
            <button
              onClick={handlePineClick}
              disabled={pineLoading}
              className="text-sm text-emerald-600 dark:text-emerald-400 hover:underline inline-flex items-center gap-1.5 font-medium disabled:opacity-50"
            >
              {pineLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Code2 className="h-3.5 w-3.5" />}
              Pine Script
            </button>
          )}
          {msg.paperAccountId && (
            <Link
              to={`/paper-trading?account=${encodeURIComponent(msg.paperAccountId)}`}
              className="text-sm text-primary hover:underline inline-flex items-center gap-1.5 font-medium"
            >
              <LayoutDashboard className="h-3.5 w-3.5" />
              {t("paper.title")}
            </Link>
          )}
          {msg.shadowId && (
            <a
              href={`/shadow-reports/${encodeURIComponent(msg.shadowId)}?format=html`}
              target="_blank"
              rel="noopener noreferrer"
              className="text-sm text-teal-600 dark:text-teal-400 hover:underline inline-flex items-center gap-1.5 font-medium"
            >
              <FileText className="h-3.5 w-3.5" />
              Shadow Report
            </a>
          )}
        </div>
        {showPine && pineCode && (
          <PineScriptViewer code={pineCode} onClose={() => setShowPine(false)} />
        )}
      </div>
    </div>
  );
}
