import { createContext, useContext, useEffect, useState, type ReactNode } from 'react';
import { setGlobalFilter, type GlobalFilter } from '../services/api';

/**
 * App-wide date range + trip scope, shown in the header and applied to every
 * data request by the api.ts interceptor. Scope is one feed at a time — Zonal
 * (default) or Local; empty dates = all time.
 */
const KEY = 'smarttruck.globalFilter';
const EMPTY: GlobalFilter = { dateFrom: '', dateTo: '', tripScope: 'ZONAL' };

function load(): GlobalFilter {
  try {
    const f = { ...EMPTY, ...JSON.parse(localStorage.getItem(KEY) ?? '{}') };
    // older saves could hold '' (page default) or 'ALL'; there is no such choice now
    if (f.tripScope !== 'LOCAL') f.tripScope = 'ZONAL';
    return f;
  } catch {
    return EMPTY;
  }
}

interface Ctx { filter: GlobalFilter; setFilter: (f: GlobalFilter) => void }
const GlobalFilterCtx = createContext<Ctx | null>(null);

export function GlobalFilterProvider({ children }: { children: ReactNode }) {
  const [filter, setState] = useState<GlobalFilter>(() => {
    const f = load();
    setGlobalFilter(f); // before the first page fetch
    return f;
  });

  useEffect(() => {
    setGlobalFilter(filter);
    try { localStorage.setItem(KEY, JSON.stringify(filter)); } catch { /* private mode */ }
  }, [filter]);

  const setFilter = (f: GlobalFilter) => {
    setGlobalFilter(f); // synchronously, so the refetch it triggers uses it
    setState(f);
  };
  return <GlobalFilterCtx.Provider value={{ filter, setFilter }}>{children}</GlobalFilterCtx.Provider>;
}

export function useGlobalFilter() {
  const ctx = useContext(GlobalFilterCtx);
  if (!ctx) throw new Error('useGlobalFilter must be used within a GlobalFilterProvider');
  return ctx;
}

/** Remount key: changing the filter re-mounts the page so it refetches. */
export function filterKey(f: GlobalFilter) {
  return `${f.dateFrom}|${f.dateTo}|${f.tripScope}`;
}
