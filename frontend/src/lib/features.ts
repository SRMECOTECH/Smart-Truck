/**
 * Build-time feature switches. VITE_ENABLE_ML=0 (production go-live, 2026-10)
 * hides everything that needs the separate ML service, which is not deployed:
 * the /ml pages and sidebar section, the Dashboard ML widgets and the driver
 * ML score. Default on, so local development is unchanged.
 */
export const ML_ENABLED = import.meta.env.VITE_ENABLE_ML !== '0';
