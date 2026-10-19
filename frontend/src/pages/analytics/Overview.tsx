import { useMemo } from 'react';
import {
  Factory, Truck, Clock, Route as RouteIcon, Users, Gauge as GaugeIcon,
  Timer, AlertTriangle, PieChart as PieIcon, MapPin, TrendingUp, Filter, Package,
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
import { useTtaKpiDrill } from '../../hooks/useKpiDrill';
import MiniKPI from '../../components/ui/MiniKPI';
import { KPI_INFO } from '../../lib/kpiInfo';
import {
  getDashKpis, getDashTimeseries, getDashGroup, getDashFunnel,
} from '../../services/ttaDashboard';
import { formatNumber } from '../../lib/formatters';

const OTD_TARGET = 95;

export default function Overview() {
  const { params, paramsKey } = useTTAFilters();
  // Bound to the analytics filter bar, so every drill below opens exactly the
  // rows its tile was computed from.
  const drill = useTtaKpiDrill();

  const { data: kpi, loading: kpiLoading } = useApi(() => getDashKpis(params), [paramsKey]);
  const { data: ts } = useApi(() => getDashTimeseries('D', params), [paramsKey]);
  const { data: dest } = useApi(() => getDashGroup('destination', 1, params), [paramsKey]);
  const { data: trans } = useApi(() => getDashGroup('transporter', 1, params), [paramsKey]);
  const { data: fun } = useApi(() => getDashFunnel(params), [paramsKey]);

  const cur = kpi?.current ?? {};

  // daily volume + 7-day moving average
  const volume = useMemo(() => {
    const s = ts?.series ?? [];
    return s.map((r: any) => {
      // trailing 7 calendar days, not 7 rows: a feed gap must not pull in weeks-old days
      const t = Date.parse(r.period);
      const win = s.filter((x: any) => { const d = Date.parse(x.period); return d <= t && d > t - 7 * 864e5; });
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
          <KPICard label="Total Trips" value={formatNumber(cur.trips)} icon={Factory} color="blue"
            info={KPI_INFO.totalTrips} drillLabel="List trips in filter"
            onDrill={() => drill('analytics.trips')} />
          <KPICard label="Deliveries" value={formatNumber(cur.deliveries)} icon={Package} color="blue"
            info={KPI_INFO.deliveries} drillLabel="List every delivery"
            onDrill={() => drill('analytics.deliveries')} />
          <KPICard label="On-time Delivery" value={cur.otd_pct != null ? `${cur.otd_pct}%` : '—'} icon={GaugeIcon}
            color={cur.otd_pct != null && cur.otd_pct >= OTD_TARGET ? 'green' : 'red'} info={KPI_INFO.otd}
            drillLabel="See the trips that missed ETA" onDrill={() => drill('analytics.otd_pct')} />
          <KPICard label="Avg Transit" value={cur.avg_transit_hours != null ? `${cur.avg_transit_hours} h` : '—'} icon={Clock} color="amber" info={KPI_INFO.avgTransit}
            drillLabel="See the slowest journeys" onDrill={() => drill('analytics.avg_transit_hours')} />
          <KPICard label="Total Distance" value={cur.total_km != null ? `${formatNumber(cur.total_km)} km` : '—'} icon={RouteIcon} color="cyan" info={KPI_INFO.totalKm}
            drillLabel="See the longest hauls" onDrill={() => drill('analytics.total_km')} />
          <KPICard label="Active Transporters" value={formatNumber(cur.transporters)} icon={Users} color="purple" info={KPI_INFO.transporters}
            drillLabel="List the carriers" onDrill={() => drill('analytics.transporters')} />
          <KPICard label="Unique Vehicles" value={formatNumber(cur.vehicles)} icon={Truck} color="blue" info={KPI_INFO.vehicles}
            drillLabel="List the vehicles" onDrill={() => drill('analytics.vehicles')} />
          <KPICard label="Avg Detention" value={cur.avg_detention_hours != null ? `${cur.avg_detention_hours} h` : '—'} icon={Timer} color="amber" info={KPI_INFO.avgDetention}
            drillLabel="See the longest detentions" onDrill={() => drill('analytics.avg_detention_hours')} />
          <KPICard label="Speed Alerts / Trip" value={cur.avg_violations_per_trip ?? '—'} icon={AlertTriangle} color="red" info={KPI_INFO.violationsPerTrip}
            drillLabel="See the trips with violations" onDrill={() => drill('analytics.avg_violations_per_trip')} />
        </div>
      )}

      {/* secondary KPI strip */}
      {!kpiLoading && (
        <div className="grid grid-cols-2 md:grid-cols-6 gap-3 mb-6">
          {([
            ['Median transit', cur.median_transit_hours, 'h', KPI_INFO.medianTransit, 'analytics.median_transit_hours', 'See the slowest journeys'],
            ['Avg delay when late', cur.avg_delay_when_late_hours, 'h', KPI_INFO.delayWhenLate, 'analytics.avg_delay_when_late_hours', 'See the worst delays'],
            ['Dispatch lead', cur.avg_dispatch_lead_hours, 'h', KPI_INFO.dispatchLead, 'analytics.avg_dispatch_lead_hours', 'See the longest lead times'],
            ['GPS uptime', cur.avg_gps_uptime, '%', KPI_INFO.gpsUptime, 'analytics.avg_gps_uptime', 'See the worst tracking coverage'],
            [`GPS compliance (≥${cur.gps_target_pct ?? 90}%)`, cur.gps_compliance_pct, '%', KPI_INFO.gpsCompliance, 'analytics.gps_compliance_pct', 'See the trips under target'],
            ['Market share', cur.market_share_pct, '%', KPI_INFO.marketShare, 'analytics.market_share_pct', 'See the market-vehicle trips'],
          ] as const).map(([label, v, unit, info, kpiKey, drillLabel]) => (
            <MiniKPI key={label} label={label} info={info} drillLabel={drillLabel}
              value={v != null ? `${v}${unit}` : null}
              onDrill={() => drill(kpiKey)} />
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
          <DonutChart data={(() => {
            // slices are shares of ALL trips: the rest go to "Others", or the
            // top 10 would be drawn as if they were the whole volume
            const top = (trans?.rows ?? []).slice(0, 10).map((r: any) => ({ name: r.name, value: r.trips }));
            const rest = (cur.trips ?? 0) - top.reduce((a: number, x: any) => a + x.value, 0);
            return rest > 0 ? [...top, { name: 'Others', value: rest, color: '#6b7280' }] : top;
          })()}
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
