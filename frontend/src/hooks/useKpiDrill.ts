import { useCallback, useMemo } from 'react';
import { useDrillDown, type DrillConfig } from '../context/DrillDownContext';
import { useTTAFilters } from '../components/tta/dashboard/FilterContext';

/**
 * Turn any KPI tile into a drill-down with one line:
 *
 *     const drill = useKpiDrill(params);
 *     <KPICard … onDrill={() => drill('analytics.otd_pct')} />
 *
 * Columns, row links, sort order and the exceptions/all split all come from the
 * backend catalog, so a page never describes a KPI's rows itself — that
 * definition is shared with every other dashboard that reads the catalog.
 *
 * `params` must be the same filters the KPI was fetched with; that is what makes
 * the drawer's totals reconcile with the number the user clicked.
 */
export interface KpiDrillOpts extends Partial<DrillConfig> {
  /** Extra filters merged over the page's own — e.g. narrowing one bar of a
   *  chart or one class of a split (`{ own_market: 'Market' }`). */
  filters?: Record<string, string>;
  /** Narrow to one entity for this call only. */
  subject?: { type: string; id: string | number | null | undefined };
}

export type KpiDrill = (kpiKey: string, opts?: KpiDrillOpts) => void;

export function useKpiDrill(
  params?: Record<string, string>,
  subject?: { type: string; id: string | number | null | undefined },
): KpiDrill {
  const { open } = useDrillDown();
  // Callers build `params` inline, so compare by value — a fresh object literal
  // on every render must not churn the callback identity.
  const paramsKey = JSON.stringify(params ?? {});

  return useCallback((kpiKey, opts) => {
    const { filters, subject: callSubject, ...cfg } = opts ?? {};
    const s = callSubject ?? subject;
    open({
      query: {
        kpiKey,
        params: filters ? { ...params, ...filters } : params,
        ...(s && s.id != null && s.id !== ''
          ? { subjectType: s.type, subjectId: s.id }
          : {}),
      },
      ...cfg,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, paramsKey, subject?.type, subject?.id]);
}

/** Drill bound to the shared Analytics filter bar — for any `/analytics/*` page. */
export function useTtaKpiDrill(subject?: { type: string; id: string | number | null | undefined }): KpiDrill {
  const { params } = useTTAFilters();
  return useKpiDrill(params, subject);
}

/** Drill bound to a simple date window — for the main Dashboard and detail pages. */
export function useDateKpiDrill(
  from?: string, to?: string,
  subject?: { type: string; id: string | number | null | undefined },
): KpiDrill {
  const params = useMemo(() => {
    const p: Record<string, string> = {};
    if (from) p.date_from = from;
    if (to) p.date_to = to;
    return p;
  }, [from, to]);
  return useKpiDrill(params, subject);
}
