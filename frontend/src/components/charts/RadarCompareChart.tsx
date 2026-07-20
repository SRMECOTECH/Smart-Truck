import {
  ResponsiveContainer, RadarChart, PolarGrid, PolarAngleAxis, PolarRadiusAxis,
  Radar, Legend, Tooltip,
} from 'recharts';
import { CHART_COLORS } from '../../lib/colors';

const PALETTE = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444'];

interface Props {
  /** rows: [{axis: 'OTD %', 'Carrier A': 80, 'Carrier B': 95}, …] all values 0–100 */
  data: Record<string, any>[];
  entities: string[];
  height?: number;
}

/** Head-to-head radar; values must be pre-normalised 0–100, bigger = better. */
export default function RadarCompareChart({ data, entities, height = 380 }: Props) {
  return (
    <ResponsiveContainer width="100%" height={height}>
      <RadarChart data={data} outerRadius="72%">
        <PolarGrid stroke="#374151" />
        <PolarAngleAxis dataKey="axis" tick={{ fill: '#9ca3af', fontSize: 11 }} />
        <PolarRadiusAxis domain={[0, 100]} tick={{ fill: '#6b7280', fontSize: 9 }} axisLine={false} />
        <Tooltip contentStyle={{ backgroundColor: CHART_COLORS.tooltipBg, border: '1px solid #374151', borderRadius: 8, color: '#f3f4f6' }} />
        <Legend wrapperStyle={{ fontSize: 11, color: '#9ca3af' }} />
        {entities.map((e, i) => (
          <Radar key={e} name={e} dataKey={e} stroke={PALETTE[i % PALETTE.length]}
            fill={PALETTE[i % PALETTE.length]} fillOpacity={0.15} strokeWidth={2} />
        ))}
      </RadarChart>
    </ResponsiveContainer>
  );
}
