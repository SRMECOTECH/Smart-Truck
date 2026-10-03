import { useNavigate } from 'react-router-dom';
import PageContainer from '../components/layout/PageContainer';
import SearchInput from '../components/ui/SearchInput';
import DataTable from '../components/ui/DataTable';
import Pagination from '../components/ui/Pagination';
import { useApi } from '../hooks/useApi';
import { usePagination } from '../hooks/usePagination';
import { listLanes } from '../services/routes';
import { formatNumber, formatDuration, formatDistance } from '../lib/formatters';
import type { PaginatedResponse } from '../types/common';
import type { LaneRow } from '../types/route';

const hours = (h: number | null) => formatDuration(h == null ? null : h * 60);

export default function RouteList() {
  const navigate = useNavigate();
  const { page, setPage, limit, search, onSearch, sortBy, sortOrder, onSort } = usePagination('trips', 'desc');
  const { data, loading } = useApi<PaginatedResponse<LaneRow>>(
    () => listLanes({ page, limit, search, sort_by: sortBy, sort_order: sortOrder }),
    [page, limit, search, sortBy, sortOrder]
  );

  const columns = [
    { key: 'origin', label: 'Origin' },
    { key: 'destination', label: 'Destination' },
    { key: 'trips', label: 'Trips', sortable: true, render: (r: LaneRow) => formatNumber(r.trips) },
    { key: 'valid_trips', label: 'Arrived', sortable: true, render: (r: LaneRow) => formatNumber(r.valid_trips) },
    { key: 'median_transit_hours', label: 'Median Transit', sortable: true, render: (r: LaneRow) => hours(r.median_transit_hours) },
    { key: 'median_dest_detention_hours', label: 'Median Detention', sortable: true, render: (r: LaneRow) => hours(r.median_dest_detention_hours) },
    { key: 'avg_km', label: 'Avg Distance', sortable: true, render: (r: LaneRow) => formatDistance(r.avg_km) },
    { key: 'transporters', label: 'Transporters', sortable: true },
    { key: 'last_trip', label: 'Last Trip', sortable: true },
  ];

  return (
    <PageContainer title="Routes">
      <div className="mb-4 w-72">
        <SearchInput value={search} onChange={onSearch} placeholder="Search origin or destination..." />
      </div>
      <DataTable
        columns={columns}
        data={data?.data || []}
        loading={loading}
        sortBy={sortBy}
        sortOrder={sortOrder}
        onSort={onSort}
        onRowClick={(r) => navigate(`/routes/${encodeURIComponent(r.origin)}/${encodeURIComponent(r.destination)}`)}
      />
      {data && <Pagination page={data.page} totalPages={data.total_pages} onPageChange={setPage} />}
    </PageContainer>
  );
}
