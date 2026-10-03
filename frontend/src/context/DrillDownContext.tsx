import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';
import DrillDownDrawer from '../components/ui/DrillDownDrawer';

/** A drill-down row. Shapes vary by KPI — trips, entities, GPS points — and the
 *  server decides which columns to show, so rows stay an open record. */
export type DrillRow = Record<string, any>;

export interface DrillColumn {
  key: string;
  label: string;
  align?: 'left' | 'right';
  /** `any` on purpose: callers narrow this to their own row type (WaypointVisit,
   *  TTAGpsPoint, …) and a stricter parameter here would reject those. */
  render?: (row: any) => ReactNode;
}

/**
 * Server-driven drill-down: name a KPI from the backend catalog and the drawer
 * fetches its rows, columns, row-link and sort order itself.
 *
 * Preferred over hand-writing `columns` + `load` — the catalog is shared with
 * every other dashboard, so a KPI's drill-down is defined once on the server
 * rather than repeated in each page that shows the tile.
 */
export interface DrillQuery {
  /** Catalog key: `analytics.otd_pct`, or a bare `otd_pct` when unambiguous. */
  kpiKey: string;
  /** The same filter params the KPI itself was fetched with — this is what
   *  makes the drawer's totals reconcile with the tile the user clicked. */
  params?: Record<string, string>;
  /** Narrow to one entity, for detail pages (driver, vehicle, transporter…). */
  subjectType?: string;
  subjectId?: string | number;
}

export interface DrillConfig {
  /** Optional when `query` is set — the API supplies the KPI's own title. */
  title?: string;
  subtitle?: string;
  /** Optional when `query` is set — the API supplies the columns. */
  columns?: DrillColumn[];
  /** route to navigate to when a row is clicked (null = row not clickable) */
  rowLink?: (row: any) => string | null;
  empty?: string;
  /** provide rows directly … */
  rows?: DrillRow[];
  /** … or a loader that fetches them (drawer shows a spinner meanwhile) */
  load?: () => Promise<DrillRow[]>;
  /** … or let the drill-down API do the work. */
  query?: DrillQuery;
  /** Basename for the CSV export. */
  exportName?: string;
}

interface Ctx {
  /** Open the left half-screen drill-down drawer with a table of rows. */
  open: (cfg: DrillConfig) => void;
  close: () => void;
}

const DrillCtx = createContext<Ctx | null>(null);

/**
 * Mounted once near the app root; any component can call useDrillDown().open().
 *
 * The drawer owns its own data loading because paging, sorting and the
 * exceptions/all toggle all re-query the server — keeping that state next to
 * the controls that change it avoids a round-trip through this provider.
 */
export function DrillDownProvider({ children }: { children: ReactNode }) {
  const [cfg, setCfg] = useState<DrillConfig | null>(null);

  const open = useCallback((c: DrillConfig) => setCfg(c), []);
  const close = useCallback(() => setCfg(null), []);

  return (
    <DrillCtx.Provider value={{ open, close }}>
      {children}
      {cfg && <DrillDownDrawer cfg={cfg} onClose={close} />}
    </DrillCtx.Provider>
  );
}

export function useDrillDown(): Ctx {
  const ctx = useContext(DrillCtx);
  if (!ctx) throw new Error('useDrillDown must be used within a DrillDownProvider');
  return ctx;
}
