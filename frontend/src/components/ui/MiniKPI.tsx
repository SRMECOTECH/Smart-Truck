import type { LucideIcon } from 'lucide-react';
import InfoDot from './InfoDot';
import type { KpiInfo } from '../../lib/kpiInfo';

interface Props {
  label: string;
  value: string | number | null | undefined;
  icon?: LucideIcon;
  /** eye-button explainer: what the KPI means + how it's calculated */
  info?: KpiInfo;
  /** good/bad accent for values that carry a verdict (e.g. "+4h vs plan") */
  tone?: 'good' | 'bad';
  /** if provided, the value becomes clickable and opens a drill-down */
  onDrill?: () => void;
  /** tooltip on the drill-able value */
  drillLabel?: string;
}

const TONE = {
  good: 'text-emerald-400',
  bad: 'text-red-400',
} as const;

/**
 * The compact sibling of `KPICard`, for dense secondary metric strips.
 *
 * Replaces the several near-identical `MiniStat` / `Stat` / `Mini` components
 * that had grown up per-page. Those were plain `<div>`s with no way to hang a
 * drill-down off them, which is why half the KPIs in the app were unclickable —
 * this one takes the same `onDrill` + `info` props as `KPICard` so both tile
 * sizes behave identically.
 */
export default function MiniKPI({ label, value, icon: Icon, info, tone, onDrill, drillLabel }: Props) {
  const shown = value == null || value === '' ? '—' : value;
  const valueClass = `text-sm font-bold ${tone ? TONE[tone] : 'text-gray-200'}`;

  return (
    <div className="bg-gray-900/70 border border-gray-800 rounded-lg px-3 py-2">
      <div className="flex items-center gap-1">
        {Icon && <Icon className="w-3 h-3 text-gray-500 shrink-0" />}
        <p className="text-[10px] text-gray-500 truncate">{label}</p>
        {info && <InfoDot title={label} what={info.what} formula={info.formula} />}
      </div>
      {onDrill ? (
        <button onClick={onDrill} title={drillLabel || 'View breakdown'}
          className={`${valueClass} text-left decoration-dotted underline-offset-4 hover:underline`}>
          {shown}
        </button>
      ) : (
        <p className={valueClass}>{shown}</p>
      )}
    </div>
  );
}
