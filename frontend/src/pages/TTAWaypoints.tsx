import { useState } from 'react';
import { MapPin, RefreshCw, Clock, Flame, Landmark, Route as RouteIcon } from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import Spinner from '../components/ui/Spinner';
import DataTable from '../components/ui/DataTable';
import SearchInput from '../components/ui/SearchInput';
import Pagination from '../components/ui/Pagination';
import KPICard from '../components/ui/KPICard';
import BarChart from '../components/charts/BarChart';
import LeafletTrackMap from '../components/tta/LeafletTrackMap';
import { useApi } from '../hooks/useApi';
import { backendApi } from '../services/api';
import { formatNumber, formatDuration, formatDateTime } from '../lib/formatters';

const DOW = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

const getWaypoints = (page: number, search: string, sort: string) =>
  backendApi.get<any>('/tta/waypoints', { params: { page, page_size: 25, search, sort } });
const getWaypointDetail = (id: number) => backendApi.get<any>(`/tta/waypoints/${id}`);
const refreshRegistry = () => backendApi.post<any>('/tta/waypoints/refresh', null, { timeout: 300000 });

export default function TTAWaypoints() {
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState('stopped_min');
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const { data, loading, refetch } = useApi(() => getWaypoints(page, search, sort), [page, search, sort]);
  const { data: detail, loading: detailLoading } = useApi(
    () => selectedId ? getWaypointDetail(selectedId) : Promise.resolve({ data: null }),
    [selectedId],
  );

  const doRefresh = async () => {
    setRefreshing(true);
    try { await refreshRegistry(); refetch(); } finally { setRefreshing(false); }
  };

  const onSort = (col: string) => { setSort(col); setPage(1); };
  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const wp = detail?.waypoint;

  return (
    <PageContainer title="Waypoint Analysis">
      {/* KPIs */}
      {data?.kpis && (
        <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
          <KPICard label="Waypoints Registered" value={formatNumber(data.kpis.waypoints)} icon={MapPin} color="blue" />
          <KPICard label="Stop Events Stored" value={formatNumber(data.kpis.total_stop_events)} icon={Flame} color="amber" />
          <KPICard label="Total Standstill" value={formatDuration(data.kpis.total_stopped_min)} icon={Clock} color="purple" />
          <KPICard label="Longest Single Stop" value={formatDuration(data.kpis.longest_stop_min)} icon={Clock} color="red" />
          <KPICard label="Worst Waypoint" value={data.kpis.worst_waypoint ? (data.kpis.worst_waypoint.length > 14 ? data.kpis.worst_waypoint.slice(0, 14) + '…' : data.kpis.worst_waypoint) : '-'} icon={Landmark} color="cyan" />
        </div>
      )}

      {/* Registry table */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-6">
        <div className="flex items-center justify-between gap-4 mb-1 flex-wrap">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <MapPin className="w-5 h-5 text-blue-400" /> Waypoint Registry
            {data && <span className="text-sm text-gray-500 font-normal">({formatNumber(data.total)})</span>}
          </h2>
          <div className="flex items-center gap-3">
            <div className="w-64">
              <SearchInput value={search} onChange={(v: string) => { setSearch(v); setPage(1); }} placeholder="Search waypoint / state…" />
            </div>
            <button onClick={doRefresh} disabled={refreshing}
              className="flex items-center gap-2 px-3 py-2 bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-300 rounded-lg text-xs font-medium disabled:opacity-50 transition-colors">
              <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? 'animate-spin' : ''}`} /> Rebuild patterns
            </button>
          </div>
        </div>
        <p className="text-xs text-gray-500 mb-4">
          Every waypoint ever seen in GPS data is stored here with its accumulated behaviour pattern — new waypoints
          register automatically on every upload. These stored patterns feed route analysis, driver analysis and ETA models.
        </p>
        <DataTable
          columns={[
            { key: 's_wpnt', label: 'Waypoint', sortable: true, render: (r: any) => (
              <span className="text-gray-200">{r.s_wpnt} <span className="text-gray-500 text-xs">({r.s_state})</span></span>
            ) },
            { key: 'stopped_min', label: 'Standstill', sortable: true, render: (r: any) => (
              <span className="text-amber-400 font-semibold">{formatDuration(r.stopped_min)}</span>
            ) },
            { key: 'stop_events', label: 'Stops', sortable: true },
            { key: 'longest_stop_min', label: 'Longest', sortable: true, render: (r: any) => formatDuration(r.longest_stop_min) },
            { key: 'total_trips', label: 'Trips', sortable: true },
            { key: 'total_vehicles', label: 'Vehicles' },
            { key: 'total_pings', label: 'Pings', sortable: true, render: (r: any) => formatNumber(r.total_pings) },
            { key: 'last_seen', label: 'Last Seen', sortable: true, render: (r: any) => formatDateTime(r.last_seen) },
          ]}
          data={data?.items ?? []}
          loading={loading}
          sortBy={sort}
          sortOrder="desc"
          onSort={onSort}
          onRowClick={(r: any) => setSelectedId(r.id)}
          emptyMessage="No waypoints yet — upload TTA GPS data"
        />
        <Pagination page={page} totalPages={totalPages} onPageChange={setPage} />
      </div>

      {/* Drill-down */}
      {selectedId && (
        <div className="bg-gray-900 rounded-xl border border-blue-900/60 p-5">
          {detailLoading ? <Spinner /> : wp && (
            <>
              <div className="flex items-start justify-between flex-wrap gap-3 mb-4">
                <div>
                  <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                    <Landmark className="w-5 h-5 text-cyan-400" /> {wp.s_wpnt}
                    <span className="text-sm text-gray-500 font-normal">({wp.s_state})</span>
                  </h2>
                  <p className="text-xs text-gray-500 mt-1">
                    First seen {formatDateTime(wp.first_seen)} · last seen {formatDateTime(wp.last_seen)} · pattern refreshed {formatDateTime(wp.last_refreshed)}
                  </p>
                </div>
                <button onClick={() => setSelectedId(null)} className="text-xs text-gray-500 hover:text-gray-300">✕ close</button>
              </div>

              <div className="grid grid-cols-2 md:grid-cols-6 gap-3 mb-5">
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Standstill</p><p className="text-lg font-bold text-amber-400">{formatDuration(wp.stopped_min)}</p></div>
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Moving Time</p><p className="text-lg font-bold text-blue-400">{formatDuration(wp.moving_min)}</p></div>
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Stop Events</p><p className="text-lg font-bold text-gray-100">{wp.stop_events}</p></div>
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Avg Stop</p><p className="text-lg font-bold text-gray-100">{formatDuration(wp.avg_stop_min)}</p></div>
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Longest Stop</p><p className="text-lg font-bold text-red-400">{formatDuration(wp.longest_stop_min)}</p></div>
                <div className="bg-gray-800/50 rounded-lg p-3"><p className="text-xs text-gray-500 mb-1">Trips / Vehicles</p><p className="text-lg font-bold text-gray-100">{wp.total_trips} / {wp.total_vehicles}</p></div>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 mb-5">
                <div>
                  <BarChart
                    data={(wp.hour_profile ?? []).map((v: number, h: number) => ({ hour: `${h}`, min: v }))}
                    xKey="hour" series={[{ key: 'min', color: '#f59e0b', label: 'Standstill min' }]} height={200} />
                  <p className="text-center text-xs text-gray-500">When trucks stand here — by hour of day</p>
                </div>
                <div>
                  <BarChart
                    data={(wp.dow_profile ?? []).map((v: number, d: number) => ({ day: DOW[d], min: v }))}
                    xKey="day" series={[{ key: 'min', color: '#8b5cf6', label: 'Standstill min' }]} height={200} />
                  <p className="text-center text-xs text-gray-500">By day of week</p>
                </div>
                <div>
                  {wp.d_lat && wp.d_long && (
                    <LeafletTrackMap
                      points={[
                        { lat: Number(wp.d_lat), lng: Number(wp.d_long), moving: false },
                        { lat: Number(wp.d_lat) + 0.0001, lng: Number(wp.d_long) + 0.0001, moving: false },
                      ]}
                      hotZones={[{ lat: Number(wp.d_lat), lng: Number(wp.d_long), minutes: Number(wp.stopped_min) || 1, label: wp.s_wpnt, reason: 'Halt' }]}
                      height={200}
                    />
                  )}
                </div>
              </div>

              <h3 className="text-sm font-semibold text-gray-300 mb-2 flex items-center gap-2">
                <RouteIcon className="w-4 h-4 text-blue-400" /> Trips through this waypoint
              </h3>
              <DataTable
                columns={[
                  { key: 'i_trip_no', label: 'Trip', render: (r: any) => <span className="text-blue-400">{r.i_trip_no}</span> },
                  { key: 'vehicle', label: 'Vehicle' },
                  { key: 'route', label: 'Route' },
                  { key: 'driver', label: 'Driver' },
                  { key: 'first_ping', label: 'Arrived', render: (r: any) => formatDateTime(r.first_ping) },
                  { key: 'stopped_min', label: 'Stood Here', render: (r: any) => <span className="text-amber-400">{formatDuration(r.stopped_min)}</span> },
                  { key: 'pings', label: 'Pings' },
                ]}
                data={detail?.visits ?? []}
              />
            </>
          )}
        </div>
      )}
    </PageContainer>
  );
}
