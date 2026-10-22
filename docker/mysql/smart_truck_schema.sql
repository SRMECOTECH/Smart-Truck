-- ============================================================================
-- Smart-Truck: MySQL 8 schema for the production VM (50 tables, 1 view, seed rows)
--
-- Run ONCE on the VM's MySQL as root (or another admin), before the first deploy:
--     mysql -u root -p < smart_truck_schema.sql
-- Change CHANGE_ME below first; the same password goes in .env (DB_PASSWORD).
--
-- Safe to re-run: CREATE ... IF NOT EXISTS, INSERT IGNORE. It never drops or
-- deletes anything. The backend (AUTO_MIGRATE=1) applies the same migrations on
-- start, so later releases add their columns/tables themselves.
--
-- Generated 2026-10-21 from a database built by the app's own bootstrap
-- (migrations/*.sql + inline DDL), so it is exactly what the app expects.
-- Regenerate after schema changes rather than editing by hand.
-- ============================================================================

CREATE DATABASE IF NOT EXISTS smart_truck CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;

-- App user. '%' because the containers connect from the docker bridge, not
-- localhost. Keep 3306 closed in the firewall.
CREATE USER IF NOT EXISTS 'smarttruck'@'%' IDENTIFIED BY 'CHANGE_ME';
GRANT ALL PRIVILEGES ON smart_truck.* TO 'smarttruck'@'%';
-- The nightly job trims binary logs after each backup.
GRANT BINLOG_ADMIN ON *.* TO 'smarttruck'@'%';
FLUSH PRIVILEGES;

USE smart_truck;


/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!40101 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*M!100616 SET @OLD_NOTE_VERBOSITY=@@NOTE_VERBOSITY, NOTE_VERBOSITY=0 */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `alerts` (
  `id` int NOT NULL AUTO_INCREMENT,
  `alert_type` varchar(30) NOT NULL,
  `severity` varchar(10) NOT NULL,
  `trip_id` int DEFAULT NULL,
  `driver_id` int DEFAULT NULL,
  `vehicle_id` int DEFAULT NULL,
  `title` varchar(255) NOT NULL,
  `message` text,
  `metadata` json DEFAULT NULL,
  `is_read` tinyint(1) DEFAULT '0',
  `is_acknowledged` tinyint(1) DEFAULT '0',
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `acknowledged_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `trip_id` (`trip_id`),
  KEY `vehicle_id` (`vehicle_id`),
  KEY `idx_alerts_unread` (`is_acknowledged`,`severity`,`created_at` DESC),
  KEY `idx_alerts_driver` (`driver_id`,`created_at` DESC),
  CONSTRAINT `alerts_ibfk_1` FOREIGN KEY (`trip_id`) REFERENCES `trips` (`id`) ON DELETE SET NULL,
  CONSTRAINT `alerts_ibfk_2` FOREIGN KEY (`driver_id`) REFERENCES `drivers` (`id`) ON DELETE SET NULL,
  CONSTRAINT `alerts_ibfk_3` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicles` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `app_settings` (
  `s_key` varchar(64) NOT NULL,
  `s_value` json NOT NULL,
  `dt_modified` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`s_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `consignors` (
  `i_cnr_id` int NOT NULL,
  `s_cnr_name` varchar(255) NOT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `dt_modified` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_cnr_id`),
  KEY `idx_consignors_name` (`s_cnr_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `customer_summary` (
  `customer_id` int NOT NULL,
  `customer_name` varchar(255) DEFAULT NULL,
  `total_trips` int DEFAULT '0',
  `total_distance_km` decimal(14,2) DEFAULT NULL,
  `avg_distance_km` decimal(10,2) DEFAULT NULL,
  `avg_duration_min` decimal(12,2) DEFAULT NULL,
  `eta_success_rate` decimal(6,2) DEFAULT NULL,
  `unique_routes` int DEFAULT '0',
  `unique_drivers` int DEFAULT '0',
  `unique_vehicles` int DEFAULT '0',
  `first_trip_date` date DEFAULT NULL,
  `last_trip_date` date DEFAULT NULL,
  `avg_trips_per_week` decimal(10,2) DEFAULT NULL,
  `top_origin` varchar(255) DEFAULT NULL,
  `top_destination` varchar(255) DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`customer_id`),
  CONSTRAINT `customer_summary_ibfk_1` FOREIGN KEY (`customer_id`) REFERENCES `customers` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `customers` (
  `id` int NOT NULL AUTO_INCREMENT,
  `cne_name` varchar(255) DEFAULT NULL,
  `cne_id` int DEFAULT NULL,
  `cust_login_id` varchar(255) DEFAULT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_customer_login` (`cust_login_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `daily_fleet_stats` (
  `stat_date` date NOT NULL,
  `total_trips` int DEFAULT '0',
  `total_deliveries` int DEFAULT NULL,
  `total_distance_km` decimal(14,2) DEFAULT NULL,
  `avg_speed` decimal(8,2) DEFAULT NULL,
  `eta_success_rate` decimal(6,2) DEFAULT NULL,
  `active_drivers` int DEFAULT '0',
  `active_vehicles` int DEFAULT '0',
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `cnr_id` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`stat_date`,`cnr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `driver_summary` (
  `driver_id` int NOT NULL,
  `driver_name` varchar(255) DEFAULT NULL,
  `driver_mobile` varchar(20) DEFAULT NULL,
  `total_trips` int DEFAULT '0',
  `total_deliveries` int DEFAULT NULL,
  `eta_met_count` int DEFAULT '0',
  `eta_known_count` int DEFAULT NULL,
  `eta_success_rate` decimal(6,2) DEFAULT '0.00',
  `avg_duration_min` decimal(12,2) DEFAULT NULL,
  `max_duration_min` decimal(12,2) DEFAULT NULL,
  `min_duration_min` decimal(12,2) DEFAULT NULL,
  `avg_speed_kmph` decimal(8,2) DEFAULT NULL,
  `vehicles_used` int DEFAULT '0',
  `total_distance_km` decimal(14,2) DEFAULT NULL,
  `avg_distance_km` decimal(10,2) DEFAULT NULL,
  `avg_eta_delay_min` decimal(12,2) DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `cnr_id` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`driver_id`,`cnr_id`),
  CONSTRAINT `driver_summary_ibfk_1` FOREIGN KEY (`driver_id`) REFERENCES `drivers` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `drivers` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(255) NOT NULL,
  `mobile1` varchar(20) DEFAULT NULL,
  `mobile2` varchar(20) DEFAULT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_driver_name_mobile` (`name`,`mobile1`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `file_uploads` (
  `id` int NOT NULL AUTO_INCREMENT,
  `original_filename` varchar(500) NOT NULL,
  `stored_filename` varchar(500) NOT NULL,
  `file_type` varchar(10) NOT NULL,
  `file_size_bytes` bigint DEFAULT NULL,
  `upload_type` varchar(50) NOT NULL,
  `status` varchar(20) DEFAULT 'pending',
  `total_records` int DEFAULT NULL,
  `records_processed` int DEFAULT '0',
  `records_failed` int DEFAULT '0',
  `error_summary` json DEFAULT NULL,
  `uploaded_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `processing_started_at` datetime DEFAULT NULL,
  `processing_completed_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_uploads_status` (`status`),
  KEY `idx_uploads_date` (`uploaded_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `geofence_purpose_types` (
  `s_purpose` varchar(32) NOT NULL,
  `s_label` varchar(64) NOT NULL,
  `s_description` varchar(255) DEFAULT NULL,
  `b_trip_resolvable` tinyint(1) NOT NULL DEFAULT '0',
  `i_sort` smallint NOT NULL DEFAULT '100',
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`s_purpose`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `geofence_purposes` (
  `i_fence_id` int NOT NULL,
  `s_purpose` varchar(32) NOT NULL,
  `i_priority` smallint NOT NULL DEFAULT '100',
  `s_source` varchar(24) NOT NULL DEFAULT 'migrated',
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_fence_id`,`s_purpose`),
  KEY `idx_gfp_purpose` (`s_purpose`,`i_fence_id`),
  CONSTRAINT `fk_gfp_purpose` FOREIGN KEY (`s_purpose`) REFERENCES `geofence_purpose_types` (`s_purpose`) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `geofences` (
  `i_fence_id` int NOT NULL AUTO_INCREMENT,
  `i_cnr_id` int NOT NULL DEFAULT '0',
  `s_node_name` varchar(255) NOT NULL,
  `s_node_key` varchar(255) NOT NULL,
  `i_node_no` int DEFAULT NULL,
  `s_role` varchar(32) NOT NULL,
  `s_fence_kind` varchar(16) NOT NULL,
  `g_boundary` polygon NOT NULL /*!80003 SRID 4326 */,
  `d_centre_lat` decimal(10,8) DEFAULT NULL,
  `d_centre_long` decimal(11,8) DEFAULT NULL,
  `i_radius_m` int DEFAULT NULL,
  `d_min_lat` decimal(10,8) DEFAULT NULL,
  `d_max_lat` decimal(10,8) DEFAULT NULL,
  `d_min_long` decimal(11,8) DEFAULT NULL,
  `d_max_long` decimal(11,8) DEFAULT NULL,
  `s_source` varchar(24) NOT NULL,
  `b_active` tinyint(1) NOT NULL DEFAULT '1',
  `s_notes` varchar(500) DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `dt_modified` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `i_boundary_version` int NOT NULL DEFAULT '1',
  PRIMARY KEY (`i_fence_id`),
  UNIQUE KEY `uq_fence` (`i_cnr_id`,`s_node_key`,`s_role`),
  KEY `idx_fence_lookup` (`s_node_key`,`s_role`,`b_active`),
  SPATIAL KEY `idx_fence_boundary` (`g_boundary`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_facility_anchors` (
  `s_node_name` varchar(255) NOT NULL,
  `s_role` varchar(32) NOT NULL,
  `d_lat` decimal(10,8) NOT NULL,
  `d_long` decimal(11,8) NOT NULL,
  `i_trips` int DEFAULT '0',
  `i_spread_m` int DEFAULT NULL,
  `dt_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`s_node_name`,`s_role`),
  KEY `idx_anchor_geo` (`d_lat`,`d_long`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_grid_agg` (
  `cnr_id` int NOT NULL,
  `mode` varchar(8) NOT NULL,
  `lat` decimal(6,2) NOT NULL,
  `lng` decimal(6,2) NOT NULL,
  `weight` bigint DEFAULT '0',
  PRIMARY KEY (`cnr_id`,`mode`,`lat`,`lng`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_hotspot_labels` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `d_lat` decimal(10,8) NOT NULL,
  `d_long` decimal(11,8) NOT NULL,
  `s_status` varchar(24) NOT NULL,
  `s_note` varchar(1000) DEFAULT NULL,
  `s_labelled_by` varchar(100) DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_label_geo` (`d_lat`,`d_long`),
  KEY `idx_label_created` (`dt_created`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_network_kpi` (
  `cnr_id` int NOT NULL,
  `waypoints` int DEFAULT '0',
  `states` int DEFAULT '0',
  `trips` int DEFAULT '0',
  `vehicles` int DEFAULT '0',
  `pings` bigint DEFAULT '0',
  `dt_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`cnr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_place_grid` (
  `i_lat_idx` int NOT NULL,
  `i_lng_idx` int NOT NULL,
  `i_trips_passing` int NOT NULL DEFAULT '0',
  `i_stops` int NOT NULL DEFAULT '0',
  `i_stop_vehicles` int NOT NULL DEFAULT '0',
  `s_stop_vehicles` varchar(255) DEFAULT NULL,
  `dt_built` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_lat_idx`,`i_lng_idx`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_silence_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `i_trip_no` bigint NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `s_device_id` varchar(50) DEFAULT NULL,
  `s_trans_name` varchar(255) DEFAULT NULL,
  `dt_from` datetime NOT NULL,
  `dt_to` datetime NOT NULL,
  `d_minutes` decimal(10,1) NOT NULL,
  `d_lat_from` decimal(10,8) NOT NULL,
  `d_lng_from` decimal(11,8) NOT NULL,
  `d_lat_to` decimal(10,8) NOT NULL,
  `d_lng_to` decimal(11,8) NOT NULL,
  `d_jump_km` decimal(9,2) NOT NULL,
  `b_moving_before` tinyint(1) NOT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_silence` (`i_trip_no`,`dt_from`),
  KEY `idx_silence_trip` (`i_trip_no`),
  KEY `idx_silence_device` (`s_device_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_state_agg` (
  `cnr_id` int NOT NULL,
  `state` varchar(10) NOT NULL,
  `trips` int DEFAULT '0',
  `vehicles` int DEFAULT '0',
  `pings` bigint DEFAULT '0',
  `moving_hours` decimal(12,1) DEFAULT '0.0',
  `stopped_hours` decimal(12,1) DEFAULT '0.0',
  PRIMARY KEY (`cnr_id`,`state`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_stop_cluster_members` (
  `cluster_id` bigint NOT NULL,
  `stop_event_id` bigint NOT NULL,
  PRIMARY KEY (`cluster_id`,`stop_event_id`),
  KEY `idx_member_stop` (`stop_event_id`),
  CONSTRAINT `gps_stop_cluster_members_ibfk_1` FOREIGN KEY (`cluster_id`) REFERENCES `gps_stop_clusters` (`id`) ON DELETE CASCADE,
  CONSTRAINT `gps_stop_cluster_members_ibfk_2` FOREIGN KEY (`stop_event_id`) REFERENCES `gps_stop_events` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_stop_clusters` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `cnr_id` int NOT NULL,
  `s_place_key` varchar(32) NOT NULL,
  `d_lat` decimal(10,8) NOT NULL,
  `d_long` decimal(11,8) NOT NULL,
  `i_radius_m` int DEFAULT NULL,
  `i_stops` int NOT NULL,
  `i_trips` int NOT NULL,
  `i_vehicles` int NOT NULL,
  `i_carriers` int NOT NULL,
  `d_median_dwell_min` decimal(10,1) DEFAULT NULL,
  `d_night_share` decimal(5,4) DEFAULT NULL,
  `d_night_share_adj` decimal(5,4) DEFAULT NULL,
  `i_median_isolation_m` int DEFAULT NULL,
  `s_nearest_node` varchar(255) DEFAULT NULL,
  `i_nearest_node_m` int DEFAULT NULL,
  `d_score` decimal(6,2) NOT NULL,
  `s_components` json DEFAULT NULL,
  `b_low_support` tinyint(1) NOT NULL DEFAULT '0',
  `s_amenity_hint` varchar(32) DEFAULT NULL,
  `dt_first_seen` datetime DEFAULT NULL,
  `dt_last_seen` datetime DEFAULT NULL,
  `dt_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_cluster_scope_score` (`cnr_id`,`d_score` DESC),
  KEY `idx_cluster_geo` (`d_lat`,`d_long`),
  KEY `idx_cluster_place` (`s_place_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_stop_events` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `i_trip_no` bigint NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `i_trans_id` varchar(50) DEFAULT NULL,
  `s_trans_name` varchar(255) DEFAULT NULL,
  `dt_start` datetime NOT NULL,
  `dt_end` datetime NOT NULL,
  `d_duration_min` decimal(10,1) NOT NULL,
  `i_hour` tinyint NOT NULL,
  `d_lat` decimal(10,8) NOT NULL,
  `d_long` decimal(11,8) NOT NULL,
  `i_spread_m` int DEFAULT NULL,
  `i_ping_count` int NOT NULL,
  `d_max_gap_min` decimal(6,1) DEFAULT NULL,
  `s_wpnt` varchar(255) DEFAULT NULL,
  `i_wpnt_mt` int DEFAULT NULL,
  `s_place_class` varchar(24) NOT NULL DEFAULT 'unclassified',
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_stop_event` (`i_trip_no`,`dt_start`),
  KEY `idx_stop_trip` (`i_trip_no`),
  KEY `idx_stop_geo` (`d_lat`,`d_long`),
  KEY `idx_stop_cnr_dur` (`cnr_id`,`d_duration_min`),
  KEY `idx_stop_class` (`s_place_class`),
  KEY `idx_stop_hour` (`i_hour`),
  KEY `idx_stop_asset_time` (`s_asset_id`,`dt_start`),
  CONSTRAINT `gps_stop_events_ibfk_1` FOREIGN KEY (`i_trip_no`) REFERENCES `tta_trips` (`i_trip_no`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_stop_extract_log` (
  `i_trip_no` bigint NOT NULL,
  `i_ping_count` int NOT NULL,
  `i_stops_found` int NOT NULL DEFAULT '0',
  `dt_extracted` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_trip_alerts` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `i_trip_no` bigint NOT NULL,
  `s_type` varchar(30) NOT NULL,
  `s_severity` varchar(10) NOT NULL,
  `s_title` varchar(255) DEFAULT NULL,
  `s_message` varchar(500) DEFAULT NULL,
  `dt_at` datetime DEFAULT NULL,
  `j_meta` json DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_gta_trip` (`i_trip_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_trip_day` (
  `i_trip_no` bigint NOT NULL,
  `d_date` date NOT NULL,
  `i_pings` int NOT NULL,
  `i_moving_pings` int NOT NULL,
  `i_dist_m` bigint NOT NULL,
  `i_speed_sum` bigint NOT NULL,
  `i_speed_n` int NOT NULL,
  PRIMARY KEY (`i_trip_no`,`d_date`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_trip_grid` (
  `i_trip_no` bigint NOT NULL,
  `s_mode` varchar(5) NOT NULL,
  `d_lat` decimal(6,2) NOT NULL,
  `d_lng` decimal(6,2) NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `i_weight` int NOT NULL,
  PRIMARY KEY (`i_trip_no`,`s_mode`,`d_lat`,`d_lng`),
  KEY `idx_gtg_cnr` (`cnr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_trip_summary` (
  `i_trip_no` bigint NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `i_pings` int NOT NULL,
  `i_moving_pings` int NOT NULL,
  `dt_first` datetime DEFAULT NULL,
  `dt_last` datetime DEFAULT NULL,
  `d_first_lat` double DEFAULT NULL,
  `d_first_lng` double DEFAULT NULL,
  `d_last_lat` double DEFAULT NULL,
  `d_last_lng` double DEFAULT NULL,
  `i_max_speed` int DEFAULT NULL,
  `d_avg_moving_speed` decimal(6,1) DEFAULT NULL,
  `i_max_cdist` bigint DEFAULT NULL,
  `dt_derived` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_trip_waypoint_hour` (
  `i_trip_no` bigint NOT NULL,
  `s_wpnt` varchar(255) NOT NULL DEFAULT '',
  `s_state` varchar(20) NOT NULL DEFAULT '',
  `i_hour` tinyint NOT NULL,
  `i_dow` tinyint NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `i_pings` int NOT NULL,
  `i_moving_pings` int NOT NULL,
  `i_stopped_pings` int NOT NULL,
  `d_moving_min` decimal(12,2) NOT NULL,
  `d_stopped_min` decimal(12,2) NOT NULL,
  `i_dist_m` bigint NOT NULL,
  `i_speed_sum` bigint NOT NULL,
  `i_speed_n` int NOT NULL,
  `i_max_speed` int DEFAULT NULL,
  `i_spd_0` int NOT NULL,
  `i_spd_1_20` int NOT NULL,
  `i_spd_21_40` int NOT NULL,
  `i_spd_41_60` int NOT NULL,
  `i_spd_61_80` int NOT NULL,
  `i_spd_80p` int NOT NULL,
  `d_lat_sum` double DEFAULT NULL,
  `d_lng_sum` double DEFAULT NULL,
  `i_latlng_n` int NOT NULL,
  `dt_first` datetime DEFAULT NULL,
  `dt_last` datetime DEFAULT NULL,
  PRIMARY KEY (`i_trip_no`,`s_wpnt`,`s_state`,`i_hour`,`i_dow`),
  KEY `idx_gtwh_wpnt` (`s_wpnt`),
  KEY `idx_gtwh_cnr` (`cnr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_waypoint_agg` (
  `cnr_id` int NOT NULL,
  `waypoint` varchar(255) NOT NULL,
  `state` varchar(10) DEFAULT NULL,
  `trips` int DEFAULT '0',
  `vehicles` int DEFAULT '0',
  `pings` bigint DEFAULT '0',
  `stopped_hours` decimal(12,1) DEFAULT '0.0',
  `moving_hours` decimal(12,1) DEFAULT '0.0',
  `dt_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`cnr_id`,`waypoint`),
  KEY `idx_wpagg_stopped` (`cnr_id`,`stopped_hours`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `gps_waypoint_hour_agg` (
  `cnr_id` int NOT NULL,
  `waypoint` varchar(255) NOT NULL,
  `hour` tinyint NOT NULL,
  `stopped_min` int DEFAULT '0',
  PRIMARY KEY (`cnr_id`,`waypoint`,`hour`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `locations` (
  `id` int NOT NULL AUTO_INCREMENT,
  `name` varchar(255) NOT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `name` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `ml_models` (
  `id` int NOT NULL AUTO_INCREMENT,
  `model_name` varchar(100) NOT NULL,
  `version` int NOT NULL,
  `model_type` varchar(50) NOT NULL,
  `target_variable` varchar(100) NOT NULL,
  `metrics` json DEFAULT NULL,
  `feature_columns` json DEFAULT NULL,
  `hyperparameters` json DEFAULT NULL,
  `model_artifact_path` varchar(500) DEFAULT NULL,
  `training_data_count` int DEFAULT NULL,
  `training_data_start` datetime DEFAULT NULL,
  `training_data_end` datetime DEFAULT NULL,
  `is_active` tinyint(1) DEFAULT '0',
  `trained_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `notes` text,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_model_version` (`model_name`,`version`),
  KEY `idx_models_active` (`model_name`,`is_active`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `predictions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `model_id` int NOT NULL,
  `trip_id` int DEFAULT NULL,
  `driver_id` int DEFAULT NULL,
  `input_features` json NOT NULL,
  `predicted_value` decimal(12,4) DEFAULT NULL,
  `prediction_type` varchar(50) NOT NULL,
  `confidence_score` decimal(5,4) DEFAULT NULL,
  `actual_value` decimal(12,4) DEFAULT NULL,
  `prediction_error` decimal(12,4) DEFAULT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `driver_id` (`driver_id`),
  KEY `idx_predictions_model_date` (`model_id`,`created_at` DESC),
  KEY `idx_predictions_trip` (`trip_id`),
  CONSTRAINT `predictions_ibfk_1` FOREIGN KEY (`model_id`) REFERENCES `ml_models` (`id`) ON DELETE CASCADE,
  CONSTRAINT `predictions_ibfk_2` FOREIGN KEY (`trip_id`) REFERENCES `trips` (`id`) ON DELETE SET NULL,
  CONSTRAINT `predictions_ibfk_3` FOREIGN KEY (`driver_id`) REFERENCES `drivers` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `route_summary` (
  `id` int NOT NULL AUTO_INCREMENT,
  `origin` varchar(255) DEFAULT NULL,
  `destination` varchar(255) DEFAULT NULL,
  `route_name` varchar(510) DEFAULT NULL,
  `trip_count` int DEFAULT '0',
  `delivery_count` int DEFAULT NULL,
  `avg_duration_min` decimal(12,2) DEFAULT NULL,
  `avg_speed_kmph` decimal(8,2) DEFAULT NULL,
  `eta_success_rate` decimal(6,2) DEFAULT NULL,
  `avg_distance_km` decimal(10,2) DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `cnr_id` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_route` (`origin`,`destination`,`cnr_id`),
  KEY `idx_route_count` (`trip_count` DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `route_time_patterns` (
  `id` int NOT NULL AUTO_INCREMENT,
  `origin` varchar(255) DEFAULT NULL,
  `destination` varchar(255) DEFAULT NULL,
  `hour_of_day` tinyint DEFAULT NULL,
  `day_of_week` tinyint DEFAULT NULL,
  `avg_duration` decimal(12,2) DEFAULT NULL,
  `trip_count` int DEFAULT '0',
  `eta_success_rate` decimal(6,2) DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_route_time` (`origin`,`destination`,`hour_of_day`,`day_of_week`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `trips` (
  `id` int NOT NULL AUTO_INCREMENT,
  `dispatch_entry_no` varchar(100) NOT NULL,
  `trip_no` bigint DEFAULT NULL,
  `trip_key` varchar(64) GENERATED ALWAYS AS (coalesce(cast(`trip_no` as char charset utf8mb4),`dispatch_entry_no`)) STORED,
  `driver_id` int DEFAULT NULL,
  `vehicle_id` int DEFAULT NULL,
  `origin_id` int DEFAULT NULL,
  `destination_id` int DEFAULT NULL,
  `customer_id` int DEFAULT NULL,
  `trip_start` datetime DEFAULT NULL,
  `trip_end` datetime DEFAULT NULL,
  `trip_eta` datetime DEFAULT NULL,
  `ata_in` datetime DEFAULT NULL,
  `ata_out` datetime DEFAULT NULL,
  `trip_closed_at` datetime DEFAULT NULL,
  `dt_created` datetime DEFAULT NULL,
  `dt_updated` datetime DEFAULT NULL,
  `trip_km` decimal(10,2) DEFAULT NULL,
  `total_dist` decimal(10,2) DEFAULT NULL,
  `cover_dist` decimal(10,2) DEFAULT NULL,
  `trip_duration_minutes` decimal(12,2) DEFAULT NULL,
  `eta_met` tinyint(1) DEFAULT NULL,
  `eta_delay_minutes` decimal(12,2) DEFAULT NULL,
  `avg_speed_kmph` decimal(8,2) DEFAULT NULL,
  `eta_data_status` varchar(25) DEFAULT 'available',
  `trip_status` varchar(20) DEFAULT NULL,
  `is_active` varchar(5) DEFAULT NULL,
  `trip_close_remark` text,
  `material_desc` varchar(500) DEFAULT NULL,
  `invoice_no` varchar(100) DEFAULT NULL,
  `invoice_date` varchar(50) DEFAULT NULL,
  `ref_no` varchar(100) DEFAULT NULL,
  `ref_date` varchar(50) DEFAULT NULL,
  `entry_type` varchar(50) DEFAULT NULL,
  `own_market_type` varchar(50) DEFAULT NULL,
  `running_sts` varchar(50) DEFAULT NULL,
  `trip_seq` int DEFAULT NULL,
  `delay_by` decimal(10,2) DEFAULT NULL,
  `device_id` varchar(100) DEFAULT NULL,
  `device_type` varchar(50) DEFAULT NULL,
  `entity_id` int DEFAULT NULL,
  `cnr_id` int DEFAULT NULL,
  `trip_scope` varchar(10) NOT NULL DEFAULT 'ZONAL',
  `created_by` varchar(100) DEFAULT NULL,
  `updated_by` varchar(100) DEFAULT NULL,
  `track_link` text,
  `data_string` text,
  `is_5am_default` tinyint(1) DEFAULT '0',
  `weather_conditions` varchar(100) DEFAULT NULL,
  `fuel_consumed` decimal(10,2) DEFAULT NULL,
  `load_weight_kg` decimal(10,2) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `dispatch_entry_no` (`dispatch_entry_no`),
  KEY `destination_id` (`destination_id`),
  KEY `customer_id` (`customer_id`),
  KEY `idx_trips_driver_id` (`driver_id`),
  KEY `idx_trips_vehicle_id` (`vehicle_id`),
  KEY `idx_trips_origin_dest` (`origin_id`,`destination_id`),
  KEY `idx_trips_eta_met` (`eta_met`),
  KEY `idx_trips_trip_start` (`trip_start`),
  KEY `idx_trips_status` (`trip_status`),
  KEY `idx_trips_driver_start` (`driver_id`,`trip_start` DESC),
  KEY `idx_trips_eta_data_status` (`eta_data_status`),
  KEY `idx_trips_scope_start` (`trip_scope`,`trip_start`),
  KEY `idx_trips_trip_key` (`trip_key`),
  CONSTRAINT `trips_ibfk_1` FOREIGN KEY (`driver_id`) REFERENCES `drivers` (`id`) ON DELETE SET NULL,
  CONSTRAINT `trips_ibfk_2` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicles` (`id`) ON DELETE SET NULL,
  CONSTRAINT `trips_ibfk_3` FOREIGN KEY (`origin_id`) REFERENCES `locations` (`id`) ON DELETE SET NULL,
  CONSTRAINT `trips_ibfk_4` FOREIGN KEY (`destination_id`) REFERENCES `locations` (`id`) ON DELETE SET NULL,
  CONSTRAINT `trips_ibfk_5` FOREIGN KEY (`customer_id`) REFERENCES `customers` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_plant_delay_cache` (
  `i_trip_no` bigint NOT NULL,
  `d_radius_km` decimal(6,2) NOT NULL DEFAULT '25.00',
  `i_benchmark_min` int NOT NULL DEFAULT '240',
  `s_gps_sig` varchar(64) DEFAULT NULL,
  `j_analysis` json NOT NULL,
  `j_insight` json DEFAULT NULL,
  `s_insight_source` varchar(30) DEFAULT NULL,
  `s_model` varchar(80) DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `dt_updated` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`,`d_radius_km`,`i_benchmark_min`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_sync_runs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `trigger_type` varchar(20) DEFAULT NULL,
  `status` varchar(20) DEFAULT NULL,
  `window_start` datetime DEFAULT NULL,
  `window_end` datetime DEFAULT NULL,
  `blocks_fetched` int DEFAULT '0',
  `trips_upserted` int DEFAULT '0',
  `gps_inserted` int DEFAULT '0',
  `gps_skipped` int DEFAULT '0',
  `gps_failed` int DEFAULT '0',
  `s_trip_scope` varchar(10) NOT NULL DEFAULT 'ZONAL',
  `legacy_trips_synced` int DEFAULT '0',
  `error` text,
  `started_at` datetime DEFAULT NULL,
  `finished_at` datetime DEFAULT NULL,
  `elapsed_seconds` decimal(10,1) DEFAULT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_sync_runs_created` (`created_at` DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_fence_metrics` (
  `i_trip_no` bigint NOT NULL,
  `s_status` varchar(16) NOT NULL,
  `i_origin_fence_id` int DEFAULT NULL,
  `i_dest_fence_id` int DEFAULT NULL,
  `dt_origin_exit` datetime DEFAULT NULL,
  `i_origin_detention_min` int DEFAULT NULL,
  `i_origin_reentries` smallint NOT NULL DEFAULT '0',
  `i_start_drift_min` int DEFAULT NULL,
  `dt_dest_entry` datetime DEFAULT NULL,
  `dt_dest_exit` datetime DEFAULT NULL,
  `i_dest_arrival_lag_min` int DEFAULT NULL,
  `i_dest_dwell_min` int DEFAULT NULL,
  `i_post_release_min` int DEFAULT NULL,
  `i_line_haul_min` int DEFAULT NULL,
  `i_pings_used` int NOT NULL DEFAULT '0',
  `dt_computed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `i_boundary_version` int DEFAULT NULL,
  PRIMARY KEY (`i_trip_no`),
  KEY `idx_fm_status` (`s_status`),
  KEY `idx_fm_origin_det` (`i_origin_detention_min`),
  CONSTRAINT `fk_fm_trip` FOREIGN KEY (`i_trip_no`) REFERENCES `tta_trips` (`i_trip_no`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_fence_visits` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `i_trip_no` bigint NOT NULL,
  `i_fence_id` int NOT NULL,
  `s_role` varchar(32) NOT NULL,
  `i_visit_seq` smallint NOT NULL,
  `dt_entry` datetime DEFAULT NULL,
  `dt_exit` datetime DEFAULT NULL,
  `i_dwell_min` int DEFAULT NULL,
  `i_pings` int NOT NULL DEFAULT '0',
  `b_entry_open` tinyint(1) NOT NULL DEFAULT '0',
  `b_exit_open` tinyint(1) NOT NULL DEFAULT '0',
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  `i_boundary_version` int DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_visit` (`i_trip_no`,`i_fence_id`,`i_visit_seq`),
  KEY `idx_visit_trip` (`i_trip_no`),
  KEY `idx_visit_fence` (`i_fence_id`,`s_role`),
  CONSTRAINT `fk_visit_trip` FOREIGN KEY (`i_trip_no`) REFERENCES `tta_trips` (`i_trip_no`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_gps` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `i_trip_no` bigint NOT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `s_device_id` varchar(50) DEFAULT NULL,
  `i_entity_id` int DEFAULT NULL,
  `s_entity_name` varchar(255) DEFAULT NULL,
  `dt_message` datetime NOT NULL,
  `d_lat` decimal(10,8) NOT NULL,
  `d_long` decimal(11,8) NOT NULL,
  `i_speed` smallint DEFAULT '0',
  `s_wpnt1` varchar(255) DEFAULT NULL,
  `i_wpnt1_mt` int DEFAULT NULL,
  `s_wpnt1_st_abbr` varchar(10) DEFAULT NULL,
  `s_wpnt2` varchar(255) DEFAULT NULL,
  `i_wpnt2_mt` int DEFAULT NULL,
  `s_wpnt2_st_abbr` varchar(10) DEFAULT NULL,
  `s_uom` char(2) DEFAULT NULL,
  `i_dist` int DEFAULT '0',
  `i_cdist` bigint DEFAULT '0',
  `s_status` varchar(50) DEFAULT NULL,
  `is_moving` tinyint(1) DEFAULT '0',
  `i_status_speed_kmph` smallint DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_gps_ping` (`i_trip_no`,`s_device_id`,`dt_message`),
  KEY `idx_gps_trip_time` (`i_trip_no`,`dt_message`),
  KEY `idx_gps_asset_time` (`s_asset_id`,`dt_message`),
  KEY `idx_gps_moving` (`i_trip_no`,`is_moving`),
  KEY `idx_gps_time` (`dt_message`),
  CONSTRAINT `tta_trip_gps_ibfk_1` FOREIGN KEY (`i_trip_no`) REFERENCES `tta_trips` (`i_trip_no`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_legs` (
  `i_trip_no` bigint NOT NULL,
  `i_trip_seq` int NOT NULL,
  `s_trip_scope` varchar(10) NOT NULL DEFAULT 'ZONAL',
  `s_store_entry_no` varchar(100) DEFAULT NULL,
  `s_shipment_id` varchar(100) DEFAULT NULL,
  `s_invoice` varchar(255) DEFAULT NULL,
  `s_cne_name` varchar(255) DEFAULT NULL,
  `s_dest_node_name` varchar(255) DEFAULT NULL,
  `i_cne_pin` int DEFAULT NULL,
  `dt_booking` datetime DEFAULT NULL,
  `dt_trip_start` datetime DEFAULT NULL,
  `dt_trip_eta` datetime DEFAULT NULL,
  `dt_trip_ata` datetime DEFAULT NULL,
  `dt_trip_end` datetime DEFAULT NULL,
  `s_close_reason` varchar(255) DEFAULT NULL,
  `dt_ata_out` datetime DEFAULT NULL,
  `dt_delivery` datetime DEFAULT NULL,
  `s_delivery_status` varchar(64) DEFAULT NULL,
  `i_delivery_delta_min` int DEFAULT NULL,
  `i_transit_time_min` int DEFAULT NULL,
  `i_detention_min` int DEFAULT NULL,
  `i_moving_time_min` int DEFAULT NULL,
  `i_stoppage_time_min` int DEFAULT NULL,
  `i_plant_vivo_min` int DEFAULT NULL,
  `i_speed_violation` int DEFAULT NULL,
  `d_distance_travelled_km` decimal(12,2) DEFAULT NULL,
  `d_uptime_pct` decimal(6,2) DEFAULT NULL,
  `dt_modified` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`,`i_trip_seq`),
  KEY `idx_legs_cne` (`s_cne_name`),
  KEY `idx_legs_dest` (`s_dest_node_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_metrics` (
  `i_trip_no` bigint NOT NULL,
  `i_sl_no` int DEFAULT NULL,
  `s_tag` varchar(20) DEFAULT NULL,
  `s_store_entry_no` varchar(100) DEFAULT NULL,
  `dt_ata_out` datetime DEFAULT NULL,
  `dt_delivery` datetime DEFAULT NULL,
  `s_delivery_status` varchar(50) DEFAULT NULL,
  `s_delivery_dur` varchar(100) DEFAULT NULL,
  `i_delivery_delta_min` int DEFAULT NULL,
  `s_transit_time` varchar(50) DEFAULT NULL,
  `i_transit_time_min` int DEFAULT NULL,
  `s_detention` varchar(50) DEFAULT NULL,
  `i_detention_min` int DEFAULT NULL,
  `s_total_moving_time` varchar(50) DEFAULT NULL,
  `i_moving_time_min` int DEFAULT NULL,
  `s_total_stoppage_time` varchar(50) DEFAULT NULL,
  `i_stoppage_time_min` int DEFAULT NULL,
  `s_plant_vivo` varchar(50) DEFAULT NULL,
  `i_plant_vivo_min` int DEFAULT NULL,
  `d_distance_travelled_km` decimal(10,2) DEFAULT NULL,
  `i_speed_violation` int DEFAULT NULL,
  `d_uptime_pct` decimal(6,2) DEFAULT NULL,
  `s_service_provider` varchar(100) DEFAULT NULL,
  `s_supplier_name` varchar(255) DEFAULT NULL,
  `s_cne_contact_no` varchar(30) DEFAULT NULL,
  `i_cne_pin` int DEFAULT NULL,
  `s_ship_to_address` varchar(500) DEFAULT NULL,
  `d_inv_qty` decimal(14,2) DEFAULT NULL,
  `s_material_desc` varchar(500) DEFAULT NULL,
  `s_asset_make` varchar(100) DEFAULT NULL,
  `s_asset_model` varchar(100) DEFAULT NULL,
  `s_close_remarks` varchar(500) DEFAULT NULL,
  `s_fo_no` varchar(100) DEFAULT NULL,
  `i_trip_seq` int DEFAULT NULL,
  `s_tta_ex_nd` varchar(100) DEFAULT NULL,
  `s_det_ex_nd` varchar(100) DEFAULT NULL,
  `raw_json` json DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`),
  KEY `idx_tta_metrics_delivery_status` (`s_delivery_status`),
  CONSTRAINT `tta_trip_metrics_ibfk_1` FOREIGN KEY (`i_trip_no`) REFERENCES `tta_trips` (`i_trip_no`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trip_route` (
  `i_trip_no` bigint NOT NULL,
  `cnr_id` int DEFAULT NULL,
  `s_landmarks` text,
  `j_landmarks` json DEFAULT NULL,
  `j_polyline` json DEFAULT NULL,
  `i_raw_pings` int NOT NULL,
  `i_points` int NOT NULL,
  `d_km` decimal(9,1) DEFAULT NULL,
  `dt_built` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`),
  KEY `idx_route_cnr` (`cnr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_trips` (
  `i_trip_no` bigint NOT NULL,
  `i_cnr_id` int DEFAULT NULL,
  `s_cnr_name` varchar(255) DEFAULT NULL,
  `s_asset_id` varchar(50) DEFAULT NULL,
  `s_device_id` varchar(50) DEFAULT NULL,
  `s_asset_type` varchar(100) DEFAULT NULL,
  `c_trip_type` varchar(20) DEFAULT NULL,
  `s_trip_type_desc` varchar(100) DEFAULT NULL,
  `s_trip_scope` varchar(10) NOT NULL DEFAULT 'ZONAL',
  `i_org_node_no` int DEFAULT NULL,
  `s_org_node_name` varchar(255) DEFAULT NULL,
  `s_load_plant` varchar(255) DEFAULT NULL,
  `s_load_plant_code` varchar(20) DEFAULT NULL,
  `i_dest_node_no` int DEFAULT NULL,
  `s_dest_node_name` varchar(255) DEFAULT NULL,
  `s_dest_node_code` varchar(20) DEFAULT NULL,
  `s_final_dest` varchar(255) DEFAULT NULL,
  `i_ext_geo_id` int DEFAULT NULL,
  `dt_booking` datetime DEFAULT NULL,
  `dt_trip_start` datetime DEFAULT NULL,
  `dt_trip_eta` datetime DEFAULT NULL,
  `dt_trip_ata` datetime DEFAULT NULL,
  `dt_trip_end` datetime DEFAULT NULL,
  `i_trans_id` varchar(50) DEFAULT NULL,
  `s_trans_name` varchar(255) DEFAULT NULL,
  `s_cne_name` varchar(255) DEFAULT NULL,
  `s_cne_code` varchar(50) DEFAULT NULL,
  `c_trip_status` varchar(30) DEFAULT NULL,
  `s_close_reason` varchar(255) DEFAULT NULL,
  `s_invoice` varchar(100) DEFAULT NULL,
  `s_card_id` varchar(50) DEFAULT NULL,
  `s_shipment_id` varchar(100) DEFAULT NULL,
  `s_event_code` varchar(50) DEFAULT NULL,
  `s_gate_entry_no` varchar(100) DEFAULT NULL,
  `s_driver_name` varchar(255) DEFAULT NULL,
  `s_driver_mobile_no` varchar(20) DEFAULT NULL,
  `i_route_id` int DEFAULT NULL,
  `i_gps_ping_count` int NOT NULL DEFAULT '0',
  `s_created_by` varchar(100) DEFAULT NULL,
  `dt_created` datetime DEFAULT CURRENT_TIMESTAMP,
  `s_modified_by` varchar(100) DEFAULT NULL,
  `dt_modified` datetime DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`i_trip_no`),
  KEY `idx_tta_trips_scope` (`s_trip_scope`,`dt_trip_start`),
  KEY `idx_tta_trips_asset` (`s_asset_id`,`dt_trip_start`),
  KEY `idx_tta_trips_device` (`s_device_id`),
  KEY `idx_tta_trips_cnr` (`i_cnr_id`),
  KEY `idx_tta_trips_start` (`dt_trip_start`),
  KEY `idx_tta_trips_status` (`c_trip_status`),
  KEY `idx_tta_trips_route` (`s_org_node_name`,`s_dest_node_name`),
  CONSTRAINT `tta_trips_ibfk_1` FOREIGN KEY (`i_cnr_id`) REFERENCES `consignors` (`i_cnr_id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_waypoint_stats` (
  `waypoint_id` int NOT NULL,
  `total_trips` int DEFAULT '0',
  `total_vehicles` int DEFAULT '0',
  `total_pings` int DEFAULT '0',
  `stopped_pings` int DEFAULT '0',
  `moving_min` decimal(12,1) DEFAULT '0.0',
  `stopped_min` decimal(12,1) DEFAULT '0.0',
  `stop_events` int DEFAULT '0',
  `avg_stop_min` decimal(10,1) DEFAULT NULL,
  `longest_stop_min` decimal(10,1) DEFAULT NULL,
  `hour_profile` json DEFAULT NULL,
  `dow_profile` json DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`waypoint_id`),
  KEY `idx_wpstats_stopped` (`stopped_min` DESC),
  CONSTRAINT `tta_waypoint_stats_ibfk_1` FOREIGN KEY (`waypoint_id`) REFERENCES `tta_waypoints` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `tta_waypoints` (
  `id` int NOT NULL AUTO_INCREMENT,
  `s_wpnt` varchar(255) NOT NULL,
  `s_state` varchar(10) DEFAULT NULL,
  `d_lat` decimal(10,8) DEFAULT NULL,
  `d_long` decimal(11,8) DEFAULT NULL,
  `first_seen` datetime DEFAULT NULL,
  `last_seen` datetime DEFAULT NULL,
  `dt_created` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_waypoint_name` (`s_wpnt`),
  KEY `idx_waypoints_state` (`s_state`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
SET @saved_cs_client     = @@character_set_client;
SET character_set_client = utf8mb4;
/*!50001 CREATE OR REPLACE VIEW `v_fence_metrics_stale` AS SELECT
 1 AS `i_trip_no`,
  1 AS `i_fence_id`,
  1 AS `s_node_name`,
  1 AS `s_reason`,
  1 AS `computed_against`,
  1 AS `current_version`,
  1 AS `dt_computed`,
  1 AS `dt_modified`,
  1 AS `b_edited_after_compute`,
  1 AS `b_recomputable` */;
SET character_set_client = @saved_cs_client;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `vehicle_summary` (
  `vehicle_id` int NOT NULL,
  `asset_id` varchar(50) DEFAULT NULL,
  `asset_type` varchar(100) DEFAULT NULL,
  `total_trips` int DEFAULT '0',
  `total_deliveries` int DEFAULT NULL,
  `drivers_used` int DEFAULT '0',
  `avg_speed_kmph` decimal(8,2) DEFAULT NULL,
  `total_distance_km` decimal(14,2) DEFAULT NULL,
  `avg_distance_km` decimal(10,2) DEFAULT NULL,
  `eta_success_rate` decimal(6,2) DEFAULT NULL,
  `last_refreshed` timestamp NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `cnr_id` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`vehicle_id`,`cnr_id`),
  CONSTRAINT `vehicle_summary_ibfk_1` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicles` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `vehicles` (
  `id` int NOT NULL AUTO_INCREMENT,
  `asset_id` varchar(50) NOT NULL,
  `asset_type` varchar(100) DEFAULT NULL,
  `trailer_type` varchar(100) DEFAULT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `asset_id` (`asset_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!40101 SET character_set_client = utf8mb4 */;
CREATE TABLE IF NOT EXISTS `waypoints` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `vehicle_id` int DEFAULT NULL,
  `trip_id` int DEFAULT NULL,
  `latitude` decimal(10,7) DEFAULT NULL,
  `longitude` decimal(10,7) DEFAULT NULL,
  `speed_kmph` decimal(8,2) DEFAULT NULL,
  `status` varchar(100) DEFAULT NULL,
  `location_text` text,
  `distance_from_prev` decimal(10,2) DEFAULT NULL,
  `recorded_at` datetime NOT NULL,
  `created_at` timestamp NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_waypoints_vehicle_time` (`vehicle_id`,`recorded_at` DESC),
  KEY `idx_waypoints_trip` (`trip_id`),
  KEY `idx_waypoints_recorded` (`recorded_at`),
  CONSTRAINT `waypoints_ibfk_1` FOREIGN KEY (`vehicle_id`) REFERENCES `vehicles` (`id`) ON DELETE SET NULL,
  CONSTRAINT `waypoints_ibfk_2` FOREIGN KEY (`trip_id`) REFERENCES `trips` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
/*!40101 SET character_set_client = @saved_cs_client */;
/*!50001 DROP VIEW IF EXISTS `v_fence_metrics_stale`*/;
/*!50001 SET @saved_cs_client          = @@character_set_client */;
/*!50001 SET @saved_cs_results         = @@character_set_results */;
/*!50001 SET @saved_col_connection     = @@collation_connection */;
/*!50001 SET character_set_client      = utf8mb4 */;
/*!50001 SET character_set_results     = utf8mb4 */;
/*!50001 SET collation_connection      = utf8mb4_0900_ai_ci */;
/*!50001 CREATE ALGORITHM=UNDEFINED */
/*!50001 VIEW `v_fence_metrics_stale` AS select `m`.`i_trip_no` AS `i_trip_no`,`f`.`i_fence_id` AS `i_fence_id`,`f`.`s_node_name` AS `s_node_name`,(case when (`m`.`i_boundary_version` is null) then 'unknown' when (`m`.`i_boundary_version` <> `f`.`i_boundary_version`) then 'drifted' else 'edited_after_compute' end) AS `s_reason`,`m`.`i_boundary_version` AS `computed_against`,`f`.`i_boundary_version` AS `current_version`,`m`.`dt_computed` AS `dt_computed`,`f`.`dt_modified` AS `dt_modified`,(`f`.`dt_modified` > `m`.`dt_computed`) AS `b_edited_after_compute`,exists(select 1 from `tta_trip_gps` `g` where (`g`.`i_trip_no` = `m`.`i_trip_no`)) AS `b_recomputable` from (`tta_trip_fence_metrics` `m` join `geofences` `f` on((`f`.`i_fence_id` in (`m`.`i_origin_fence_id`,`m`.`i_dest_fence_id`)))) where ((`m`.`i_boundary_version` is null) or (`m`.`i_boundary_version` <> `f`.`i_boundary_version`) or (`f`.`dt_modified` > `m`.`dt_computed`)) */;
/*!50001 SET character_set_client      = @saved_cs_client */;
/*!50001 SET character_set_results     = @saved_cs_results */;
/*!50001 SET collation_connection      = @saved_col_connection */;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*M!100616 SET NOTE_VERBOSITY=@OLD_NOTE_VERBOSITY */;

-- Seed rows (geofence purpose catalogue)
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET @OLD_CHARACTER_SET_RESULTS=@@CHARACTER_SET_RESULTS */;
/*!40101 SET @OLD_COLLATION_CONNECTION=@@COLLATION_CONNECTION */;
/*!40101 SET NAMES utf8mb4 */;
/*!40103 SET @OLD_TIME_ZONE=@@TIME_ZONE */;
/*!40103 SET TIME_ZONE='+00:00' */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
/*!40014 SET @OLD_FOREIGN_KEY_CHECKS=@@FOREIGN_KEY_CHECKS, FOREIGN_KEY_CHECKS=0 */;
/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;
/*M!100616 SET @OLD_NOTE_VERBOSITY=@@NOTE_VERBOSITY, NOTE_VERBOSITY=0 */;

SET @OLD_AUTOCOMMIT=@@AUTOCOMMIT, @@AUTOCOMMIT=0;
LOCK TABLES `geofence_purpose_types` WRITE;
/*!40000 ALTER TABLE `geofence_purpose_types` DISABLE KEYS */;
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('CHECKPOINT','Checkpoint','Toll, border or inspection point.',0,70,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('DESTINATION','Destination','Trip ends here. Arrival lag and dwell are measured against it.',1,20,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('LOADING_PLANT','Loading Plant','Material is loaded here. Not yet trip-resolvable: the feed has no column for it.',0,30,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('ORIGIN','Origin','Trip starts here. Origin detention is measured from its exit.',1,10,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('PARKING','Parking / Yard','Authorised rest or staging area. Dwell here is not detention.',0,60,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('WAREHOUSE','Warehouse','Storage / transhipment point.',0,40,'2026-10-20 12:04:31');
INSERT IGNORE INTO `geofence_purpose_types` VALUES ('WEIGHBRIDGE','Weighbridge','Weighing station. A short expected dwell.',0,50,'2026-10-20 12:04:31');
/*!40000 ALTER TABLE `geofence_purpose_types` ENABLE KEYS */;
UNLOCK TABLES;
COMMIT;
SET AUTOCOMMIT=@OLD_AUTOCOMMIT;

SET @OLD_AUTOCOMMIT=@@AUTOCOMMIT, @@AUTOCOMMIT=0;
LOCK TABLES `geofence_purposes` WRITE;
/*!40000 ALTER TABLE `geofence_purposes` DISABLE KEYS */;
/*!40000 ALTER TABLE `geofence_purposes` ENABLE KEYS */;
UNLOCK TABLES;
COMMIT;
SET AUTOCOMMIT=@OLD_AUTOCOMMIT;
/*!40103 SET TIME_ZONE=@OLD_TIME_ZONE */;

/*!40101 SET SQL_MODE=@OLD_SQL_MODE */;
/*!40014 SET FOREIGN_KEY_CHECKS=@OLD_FOREIGN_KEY_CHECKS */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
/*!40101 SET CHARACTER_SET_RESULTS=@OLD_CHARACTER_SET_RESULTS */;
/*!40101 SET COLLATION_CONNECTION=@OLD_COLLATION_CONNECTION */;
/*M!100616 SET NOTE_VERBOSITY=@OLD_NOTE_VERBOSITY */;
