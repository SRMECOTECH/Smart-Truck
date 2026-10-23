import { Gauge, LayoutDashboard, Users, MapPin, Route, Truck, Brain, Database, Building2, Factory, Satellite, Flame, GitCompareArrows, BarChart3, Cloud, Handshake, ShieldAlert, Activity } from 'lucide-react';

export const NAV_ITEMS = [
  { path: '/', label: 'Dashboard', icon: LayoutDashboard },
  { path: '/analytics', label: 'TTA Analytics', icon: BarChart3 },
  { path: '/operations', label: 'Operations', icon: Gauge },
  { path: '/trips', label: 'Trips', icon: Satellite },
  { path: '/tta-waypoints', label: 'Waypoint Analysis', icon: MapPin },
  { path: '/tta-network', label: 'GPS Network', icon: Flame },
  { path: '/tta-hotspots', label: 'Pilferage Hotspots', icon: ShieldAlert },
  // Trips + transporters benchmarking, tabbed on one page.
  { path: '/tta-compare', label: 'Compare & Benchmark', icon: GitCompareArrows },
  { path: '/drivers', label: 'Drivers', icon: Users },
  { path: '/routes', label: 'Routes', icon: Route },
  { path: '/vehicles', label: 'Vehicles', icon: Truck },
  { path: '/transporters', label: 'Transporters', icon: Handshake },
  { path: '/consignors', label: 'Consignors', icon: Factory },
  { path: '/consignees', label: 'Consignees', icon: Building2 },
  { path: '/ml', label: 'ML Insights', icon: Brain },
  { path: '/etl-monitor', label: 'ETL Monitor', icon: Activity },
  { path: '/etl-sync', label: 'ETL Sync', icon: Cloud },
  { path: '/migration', label: 'Migration', icon: Database },
];

export const SEVERITY_STYLES: Record<string, string> = {
  critical: 'bg-red-900/40 text-red-400 border border-red-800',
  high: 'bg-red-900/40 text-red-400 border border-red-800',
  warning: 'bg-amber-900/40 text-amber-400 border border-amber-800',
  medium: 'bg-amber-900/40 text-amber-400 border border-amber-800',
  info: 'bg-blue-900/40 text-blue-400 border border-blue-800',
  low: 'bg-emerald-900/40 text-emerald-400 border border-emerald-800',
};
