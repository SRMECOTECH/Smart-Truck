import { Fragment, lazy, Suspense, type ReactNode } from 'react';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import { ML_ENABLED } from './lib/features';
import Sidebar from './components/layout/Sidebar';
import Spinner from './components/ui/Spinner';
import { ConsignorProvider } from './context/ConsignorContext';
import { DrillDownProvider } from './context/DrillDownContext';
import { GlobalFilterProvider, useGlobalFilter, filterKey } from './context/GlobalFilterContext';
import GlobalFilterBar from './components/layout/GlobalFilterBar';
import { parseConsignorPath } from './lib/consignor';

const Dashboard = lazy(() => import('./pages/Dashboard'));
const DriverList = lazy(() => import('./pages/DriverList'));
const DriverDetail = lazy(() => import('./pages/DriverDetail'));
const RouteList = lazy(() => import('./pages/RouteList'));
const Operations = lazy(() => import('./pages/Operations'));
const RouteDetailPage = lazy(() => import('./pages/RouteDetail'));
const VehicleList = lazy(() => import('./pages/VehicleList'));
const VehicleDetail = lazy(() => import('./pages/VehicleDetail'));
const ConsigneeList = lazy(() => import('./pages/ConsigneeList'));
const ConsigneeDetail = lazy(() => import('./pages/ConsigneeDetail'));
const ConsignorList = lazy(() => import('./pages/ConsignorList'));
const ConsignorDetail = lazy(() => import('./pages/ConsignorDetail'));
const TransporterList = lazy(() => import('./pages/TransporterList'));
const TransporterDetail = lazy(() => import('./pages/TransporterDetail'));
const Migration = lazy(() => import('./pages/Migration'));
const EtlSync = lazy(() => import('./pages/EtlSync'));
const EtlMonitor = lazy(() => import('./pages/EtlMonitor'));
const TTAData = lazy(() => import('./pages/TTAData'));
const TTATripDetail = lazy(() => import('./pages/TTATripDetail'));
const TTATripAnalysis = lazy(() => import('./pages/TTATripAnalysis'));
const TTANetwork = lazy(() => import('./pages/TTANetwork'));
const TTAWaypoints = lazy(() => import('./pages/TTAWaypoints'));
const TTAHotspots = lazy(() => import('./pages/TTAHotspots'));
const TTACompare = lazy(() => import('./pages/TTACompare'));

// TTA Analytics (Master Reporting) pages
const AnalyticsLayout = lazy(() => import('./pages/analytics/AnalyticsLayout'));
const AnalyticsOverview = lazy(() => import('./pages/analytics/Overview'));
const AnalyticsTrends = lazy(() => import('./pages/analytics/Trends'));
const AnalyticsTransporters = lazy(() => import('./pages/analytics/Transporters'));
const AnalyticsLanes = lazy(() => import('./pages/analytics/Lanes'));
const AnalyticsGeoMap = lazy(() => import('./pages/analytics/GeoMap'));
const AnalyticsHeatmaps = lazy(() => import('./pages/analytics/Heatmaps'));
const AnalyticsFleet = lazy(() => import('./pages/analytics/Fleet'));
const AnalyticsDistributions = lazy(() => import('./pages/analytics/Distributions'));
const AnalyticsExplorer = lazy(() => import('./pages/analytics/Explorer'));

// ML Pages
const MLHub = lazy(() => import('./pages/ml/MLHub'));
const ETAPredictor = lazy(() => import('./pages/ml/ETAPredictor'));
const SLAPredictor = lazy(() => import('./pages/ml/SLAPredictor'));
const AnomalyScanner = lazy(() => import('./pages/ml/AnomalyScanner'));
const DriverScorer = lazy(() => import('./pages/ml/DriverScorer'));
const FatigueMonitor = lazy(() => import('./pages/ml/FatigueMonitor'));
const DriverRecommender = lazy(() => import('./pages/ml/DriverRecommender'));
const DemandForecaster = lazy(() => import('./pages/ml/DemandForecaster'));
const RouteOptimizer = lazy(() => import('./pages/ml/RouteOptimizer'));
const ClientForecast = lazy(() => import('./pages/ml/ClientForecast'));
const ModelRegistry = lazy(() => import('./pages/ml/ModelRegistry'));

/** Re-mounts the routed page when the app-wide filter changes, so it refetches. */
function FilterKeyed({ children }: { children: ReactNode }) {
  const { filter } = useGlobalFilter();
  return <Fragment key={filterKey(filter)}>{children}</Fragment>;
}

export default function App() {
  // Consignor scope lives in the URL prefix (/consignor/:id/...). Mounting the
  // router under that basename keeps every route/link below unchanged.
  const { basename } = parseConsignorPath();
  return (
    <BrowserRouter basename={basename}>
      <ConsignorProvider>
      <GlobalFilterProvider>
      <DrillDownProvider>
      <div className="flex min-h-screen bg-gray-950 text-gray-100">
        <Sidebar />
        <main className="flex-1 overflow-y-auto p-6">
          <GlobalFilterBar />
          <Suspense fallback={<Spinner />}>
            <FilterKeyed>
            <Routes>
              <Route path="/" element={<Dashboard />} />
              <Route path="/drivers" element={<DriverList />} />
              <Route path="/drivers/:id" element={<DriverDetail />} />
              {/* Unified Trips section (TTA-powered; resolves legacy trip ids too) */}
              <Route path="/trips" element={<TTAData />} />
              <Route path="/trips/:tripNo" element={<TTATripDetail />} />
              <Route path="/trips/:tripNo/analysis" element={<TTATripAnalysis />} />
              <Route path="/operations" element={<Operations />} />
              <Route path="/routes" element={<RouteList />} />
              <Route path="/routes/:origin/:destination" element={<RouteDetailPage />} />
              <Route path="/vehicles" element={<VehicleList />} />
              <Route path="/vehicles/:id" element={<VehicleDetail />} />
              <Route path="/consignees" element={<ConsigneeList />} />
              <Route path="/consignees/:name" element={<ConsigneeDetail />} />
              <Route path="/consignors" element={<ConsignorList />} />
              <Route path="/consignors/:id" element={<ConsignorDetail />} />
              <Route path="/transporters" element={<TransporterList />} />
              <Route path="/transporters/:name" element={<TransporterDetail />} />
              <Route path="/migration" element={<Migration />} />
              <Route path="/etl-monitor" element={<EtlMonitor />} />
              <Route path="/etl-sync" element={<EtlSync />} />
              {/* Back-compat for old /tta URLs */}
              <Route path="/tta" element={<TTAData />} />
              <Route path="/tta/:tripNo" element={<TTATripDetail />} />
              <Route path="/tta/:tripNo/analysis" element={<TTATripAnalysis />} />
              <Route path="/tta-network" element={<TTANetwork />} />
              <Route path="/tta-waypoints" element={<TTAWaypoints />} />
              <Route path="/tta-hotspots" element={<TTAHotspots />} />
              <Route path="/tta-compare" element={<TTACompare />} />

              {/* TTA Analytics — master reporting suite (shared global filters) */}
              <Route path="/analytics" element={<AnalyticsLayout />}>
                <Route index element={<AnalyticsOverview />} />
                <Route path="trends" element={<AnalyticsTrends />} />
                <Route path="transporters" element={<AnalyticsTransporters />} />
                <Route path="lanes" element={<AnalyticsLanes />} />
                <Route path="geo" element={<AnalyticsGeoMap />} />
                <Route path="heatmaps" element={<AnalyticsHeatmaps />} />
                <Route path="fleet" element={<AnalyticsFleet />} />
                <Route path="distributions" element={<AnalyticsDistributions />} />
                <Route path="explorer" element={<AnalyticsExplorer />} />
              </Route>

              {/* ML Pages — need the ML service; hidden when VITE_ENABLE_ML=0 */}
              {ML_ENABLED && <>
              <Route path="/ml" element={<MLHub />} />
              <Route path="/ml/eta" element={<ETAPredictor />} />
              <Route path="/ml/sla" element={<SLAPredictor />} />
              <Route path="/ml/anomaly" element={<AnomalyScanner />} />
              <Route path="/ml/driver-scorer" element={<DriverScorer />} />
              <Route path="/ml/fatigue" element={<FatigueMonitor />} />
              <Route path="/ml/recommender" element={<DriverRecommender />} />
              <Route path="/ml/demand" element={<DemandForecaster />} />
              <Route path="/ml/route-optimizer" element={<RouteOptimizer />} />
              <Route path="/ml/client-forecast" element={<ClientForecast />} />
              <Route path="/ml/models" element={<ModelRegistry />} />
              </>}
            </Routes>
            </FilterKeyed>
          </Suspense>
        </main>
      </div>
      </DrillDownProvider>
      </GlobalFilterProvider>
      </ConsignorProvider>
    </BrowserRouter>
  );
}
