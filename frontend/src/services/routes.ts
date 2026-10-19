import { backendApi } from './api';

export const listRoutes = (params: Record<string, any>) => backendApi.get('/routes', { params });
export const getRouteDetail = (origin: string, destination: string) => backendApi.get('/routes/detail', { params: { origin, destination } });

// TTA lanes (both feeds). Empty strings are dropped so the backend applies its defaults.
const clean = (p: Record<string, any>) => Object.fromEntries(Object.entries(p).filter(([, v]) => v !== '' && v != null));
export const listLanes = (params: Record<string, any>) => backendApi.get('/routes/lanes', { params: clean(params) });
export const getLane = (params: { origin: string; destination: string; date_from?: string; date_to?: string; trip_scope?: string }) =>
  backendApi.get('/routes/lane', { params: clean(params) });
export const getLaneTrips = (params: { origin: string; destination: string; date_from?: string; date_to?: string; trip_scope?: string }) =>
  backendApi.get('/routes/lane/trips', { params: clean(params) });
export const getEvidence = (params: { trip_id: number; from: string; to: string }) =>
  backendApi.get('/routes/evidence', { params });
