import { useMemo } from 'react';
import {
  Factory, Truck, Clock, Route as RouteIcon, Users, Gauge as GaugeIcon,
  Timer, AlertTriangle, PieChart as PieIcon, MapPin, TrendingUp, Filter,
} from 'lucide-react';
import PageContainer from '../../components/layout/PageContainer';
import Spinner from '../../components/ui/Spinner';
import KPICard from '../../components/ui/KPICard';
import ChartCard from '../../components/ui/ChartCard';
import DonutChart from '../../components/charts/DonutChart';
import GaugeChart from '../../components/charts/GaugeChart';
import DualAxisChart from '../../components/charts/DualAxisChart';
import FunnelStages from '../../components/charts/FunnelStages';
import HBarChart from '../../components/charts/HBarChart';
import { useApi } from '../../hooks/useApi';
import { useTTAFilters } from '../../components/tta/dashboard/FilterContext';
import {
  getDashKpis, getDashTimeseries, getDashGroup, getDashFunnel,
} from '../../services/ttaDashboard';
import { formatNumber } from '../../lib/formatters';

const OTD_TARGET = 95;

export default function Overview() {
  const { params, paramsKey } = useTTAFilters();

  const { data: kpi, loading: kpiLoading } = useApi(() => getDashKpis(params), [paramsKey]);
  const { data: ts } = useApi(() => getDashTimeseries('D', params), [paramsKey]);
  const { data: dest } = useApi(() => getDashGroup('destination', 1, params), [paramsKey]);
  const { data: trans } = useApi(() => getDashGroup('transporter', 1, params), [paramsKey]);
  const { data: fun } = useApi(() => getDashFunnel(params), [paramsKey]);

  const cur = kpi?.current ?? {};

  // daily volume + 7-day moving average
  const volume = useMemo(() => {
    const s = ts?.series ?? [];
    return s.map((r: any, i: number) => {
      const win = s.slice(Math.max(0, i - 6), i + 1);
      return { ...r, ma7: win.reduce((a: number, x: any) => a + x.trips, 0) / win.length };
    });
  }, [ts]);

  const split = cur.otd_pct != null ? [
    { name: 'On time', value: cur.otd_pct, color: '#22c55e' },
    { name: 'Delayed', value: Math.max(100 - cur.otd_pct, 0), color: '#ef4444' },
  ] : [];

  return (
    <PageContainer title="🏭 Executive Overview">
      {/* KPI cards */}
      {kpiLoading ? <Spinner /> : (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
          <KPICard label="Total Trips" value={formatNumber(cur.trips)} icon={Factory} color="blue" />
          <KPICard label="On-time Delivery" value={cur.otd_pct != null ? `${cur.otd_pct}%` : '—'} icon={GaugeIcon}
            color={cur.otd_pct != null && cur.otd_pct >= OTD_TARGET ? 'green' : 'red'} />
          <KPICard label="Avg Transit" value={cur.avg_transit_hours != null ? `${cur.avg_transit_hours} h` : '—'} icon={Clock} color="amber" />
          <KPICard label="Total Distance" value={cur.total_km != null ? `${formatNumber(cur.total_km)} km` : '—'} icon={RouteIcon} color="cyan" />
          <KPICard label="Active Transporters" value={formatNumber(cur.transporters)} icon={Users} color="purple" />
          <KPICard label="Unique Vehicles" value={formatNumber(cur.vehicles)} icon={Truck} color="blue" />
          <KPICard label="Avg Detention" value={cur.avg_detention_hours != null ? `${cur.avg_detention_hours} h` : '—'} icon={Timer} color="amber" />
          <KPICard label="Speed Alerts / Trip" value={cur.avg_violations_per_trip ?? '—'} icon={AlertTriangle} color="red" />
        </div>
      )}

      {/* secondary KPI strip */}
      {!kpiLoading && (
        <div className="grid grid-cols-2 md:grid-cols-6 gap-3 mb-6">
          {[
            ['Median transit', cur.median_transit_hours, 'h'],
            ['Avg delay when late', cur.avg_delay_when_late_hours, 'h'],
            ['Plant vivo', cur.avg_plant_vivo_hours, 'h'],
            ['Dispatch lead', cur.avg_dispatch_lead_hours, 'h'],
            ['GPS uptime', cur.avg_gps_uptime, '%'],
            ['Market share', cur.market_share_pct, '%'],
          ].map(([label, v, unit]) => (
            <div key={label as string} className="bg-gray-900/70 border border-gray-800 rounded-lg px-3 py-2">
              <p className="text-[10px] text-gray-500">{label}</p>
              <p className="text-sm font-bold text-gray-200">{v != null ? `${v}${unit}` : '—'}</p>
            </div>
          ))}
        </div>
      )}

      <div className="grid lg:grid-cols-3 gap-6 mb-6">
        <ChartCard title="Daily Dispatch Volume" icon={TrendingUp} iconColor="text-cyan-400" className="lg:col-span-2"
          explain="Trips leaving the plant each day, with a 7-day moving average — dips reveal production, ordering or truck-availability problems.">
          <DualAxisChart data={volume} xKey="period" height={280} series={[
            { key: 'trips', label: 'Trips', color: '#06b6d4', type: 'area' },
            { key: 'ma7', label: '7-day avg', color: '#ffd166', dashed: true },
          ]} />
        </ChartCard>
        <ChartCard title="OTD vs Target" icon={GaugeIcon} iconColor="text-emerald-400"
          explain={`Share of delivered trips on time vs the ${OTD_TARGET}% service target — every point below target is a broken customer promise.`}>
          <GaugeChart value={cur.otd_pct} target={OTD_TARGET} label="OTD %" height={250} />
        </ChartCard>
      </div>

      <div className="grid lg:grid-cols-3 gap-6 mb-6">
        <ChartCard title="Transit Time vs On-time Performance" icon={Clock} iconColor="text-amber-400" className="lg:col-span-2"
          explain="Orange rising while green falls = journeys genuinely slower; OTD falling with flat transit = promises are set too tight.">
          <DualAxisChart data={ts?.series ?? []} xKey="period" height={280} rightDomain={[0, 100]}
            series={[
              { key: 'avg_transit_hours', label: 'Avg transit (h)', color: '#f59e0b' },
              { key: 'otd_pct', label: 'OTD %', color: '#22c55e', axis: 'right' },
            ]} />
        </ChartCard>
        <ChartCard title="Delivery Status Split" icon={PieIcon} iconColor="text-green-400"
          explain="Share of trips delivered on time vs delayed (of trips with a recorded delivery status).">
          {split.length ? <DonutChart data={split} height={280} /> :
            <p className="text-gray-500 text-sm py-8">No delivery status recorded yet</p>}
        </ChartCard>
      </div>

      <div className="grid lg:grid-cols-2 gap-6 mb-6">
        <ChartCard title="Top 10 Destinations" icon={MapPin} iconColor="text-blue-400"
          explain="Busiest destinations coloured by OTD — a long red bar is a major customer location getting poor service; fix those lanes first.">
          <HBarChart data={(dest?.rows ?? []).slice(0, 10)} nameKey="name" valueKey="trips"
            valueLabel="Trips" colorByKey="otd_pct" colorLo={50} colorHi={100} />
        </ChartCard>
        <ChartCard title="Volume Share — Top 10 Transporters" icon={Users} iconColor="text-purple-400"
          explain="Concentration risk: two or three dominant slices mean the business depends on few carriers.">
          <DonutChart data={(trans?.rows ?? []).slice(0, 10).map((r: any) => ({ name: r.name, value: r.trips }))}
            height={300} innerRadius={55} />
        </ChartCard>
      </div>

      <ChartCard title="Trip Lifecycle Funnel" icon={Filter} iconColor="text-cyan-400"
        explain="How many trips record each milestone — step-downs reveal tracking gaps (trips that never record an arrival), not vanished trucks. Blind spots undermine every other metric.">
        {fun ? <FunnelStages stages={fun.stages} /> : <Spinner />}
      </ChartCard>
    </PageContainer>
  );
}
