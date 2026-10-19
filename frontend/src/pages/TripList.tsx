import { useNavigate } from 'react-router-dom';
import { MapPin, Package, CheckCircle, Clock, Gauge, Target, Activity } from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import KPICard from '../components/ui/KPICard';
import SearchInput from '../components/ui/SearchInput';
import DataTable from '../components/ui/DataTable';
import Pagination from '../components/ui/Pagination';
import Badge from '../components/ui/Badge';
import { useApi } from '../hooks/useApi';
import { useKpiDrill } from '../hooks/useKpiDrill';
import { usePagination } from '../hooks/usePagination';
import { listTrips, getTripStats } from '../services/trips';
import { formatNumber, formatPercent, formatSpeed, formatDuration, formatDateTime } from '../lib/formatters';
import type { PaginatedResponse } from '../types/common';
import type { TripRow, TripStats } from '../types/trip';

export default function TripList() {
  const navigate = useNavigate();
  const { page, setPage, limit, search, onSearch, sortBy, sortOrder, onSort } = usePagination('trip_start', 'desc');
  const { data: stats } = useApi<TripStats>(() => getTripStats());
  // `/trips/stats` counts only trips with both a start and an arrival; the
  // triplist.* specs apply that same base, so the drawer matches these tiles.
  const drill = useKpiDrill();
  const { data, loading } = useApi<PaginatedResponse<TripRow>>(
    () => listTrips({ page, limit, search, sort_by: sortBy, sort_order: sortOrder }),
    [page, limit, search, sortBy, sortOrder]
  );

  const etaColor = stats?.eta_success_rate != null ? (stats.eta_success_rate >= 90 ? 'green' : stats.eta_success_rate >= 80 ? 'amber' : 'red') : 'red';

  const columns = [
    { key: 'dispatch_entry_no', label: 'Dispatch#' },
    // one row per delivery, as eTrans lists them
    { key: 'trip_seq', label: 'Drop', render: (r: any) => r.trip_seq ?? 1 },
    { key: 'driver_name', label: 'Driver' },
    { key: 'asset_id', label: 'Vehicle' },
    { key: 'origin_name', label: 'Origin' },
    { key: 'destination_name', label: 'Destination' },
    { key: 'trip_start', label: 'Start', render: (r: TripRow) => formatDateTime(r.trip_start) },
    { key: 'trip_duration_minutes', label: 'Duration', sortable: true, render: (r: TripRow) => formatDuration(r.trip_duration_minutes) },
    { key: 'eta_met', label: 'ETA Met', render: (r: TripRow) => <Badge label={r.eta_met == null ? 'Unknown' : r.eta_met ? 'Yes' : 'No'} variant={r.eta_met == null ? 'neutral' : r.eta_met ? 'success' : 'danger'} /> },
    { key: 'avg_speed_kmph', label: 'Speed', sortable: true, render: (r: TripRow) => formatSpeed(r.avg_speed_kmph) },
    { key: 'trip_status', label: 'Status' },
  ];

  return (
    <PageContainer title="Trips">
      {stats && (
        <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-7 gap-4 mb-6">
          <KPICard label="Total Trips" value={formatNumber(stats.total_trips)} icon={MapPin} color="blue"
            drillLabel="List these trips" onDrill={() => drill('triplist.total_trips')} />
          <KPICard label="Deliveries" value={formatNumber(stats.total_deliveries)} icon={Package} color="blue"
            drillLabel="List every delivery" onDrill={() => drill('triplist.total_deliveries')} />
          <KPICard label="Completed" value={formatNumber(stats.completed_trips)} icon={CheckCircle} color="green"
            drillLabel="List the completed trips" onDrill={() => drill('triplist.completed_trips')} />
          <KPICard label="Active" value={formatNumber(stats.active_trips)} icon={Activity} color="amber"
            drillLabel="List the running trips" onDrill={() => drill('triplist.active_trips')} />
          <KPICard label="Avg Duration" value={formatDuration(stats.avg_duration_minutes)} icon={Clock} color="purple"
            drillLabel="See the longest trips" onDrill={() => drill('triplist.avg_duration_minutes')} />
          <KPICard label="Avg Speed" value={formatSpeed(stats.avg_speed_kmph)} icon={Gauge} color="cyan"
            drillLabel="See the fastest trips" onDrill={() => drill('triplist.avg_speed_kmph')} />
          <KPICard label="ETA Rate" value={formatPercent(stats.eta_success_rate)} icon={Target} color={etaColor}
            drillLabel="See the trips that missed ETA" onDrill={() => drill('triplist.eta_success_rate')} />
        </div>
      )}
      <div className="mb-4 w-72">
        <SearchInput value={search} onChange={onSearch} placeholder="Search trips..." />
      </div>
      <DataTable
        columns={columns}
        data={data?.data || []}
        loading={loading}
        sortBy={sortBy}
        sortOrder={sortOrder}
        onSort={onSort}
        onRowClick={(r) => navigate(`/trips/${r.id}`)}
      />
      {data && <Pagination page={data.page} totalPages={data.total_pages} onPageChange={setPage} />}
    </PageContainer>
  );
}
