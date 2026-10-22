-- ============================================================================
-- Smart-Truck: wipe the old version's database before deploying this release.
--
-- Drops every table and view in the CONNECTED database. The new schema is then
-- created by the new backend when it starts (backend/app/core/bootstrap.py
-- applies every file in migrations/), and history is reloaded from eTrans
-- with initial_load.
--
-- Two guards stop it with an error before anything is dropped:
--   - the connected database is not @confirm_db (wrong database);
--   - another session of the same MySQL user is connected (old app still
--     running, which would keep writing).
--
-- Run (mysql CLI; it uses DELIMITER):
--   mysql -u smarttruck -p smart_truck < clean_database.sql
-- There is deliberately no USE statement: the database named on the command
-- line is the only one this script can touch.
-- ============================================================================

-- Must equal the database you connect to (DB_NAME in .env).
SET @confirm_db = 'smart_truck';

-- 1 = keep hand-made geofences (geofences, geofence_purposes, geofence_purpose_types).
SET @keep_geofences = 0;

-- What is there before the wipe.
SELECT DATABASE() AS connected_db, TABLE_TYPE, COUNT(*) AS objects
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
GROUP BY TABLE_TYPE;

DROP PROCEDURE IF EXISTS st_clean_database;

DELIMITER //
CREATE PROCEDURE st_clean_database(IN confirm_db VARCHAR(64), IN keep_geofences TINYINT)
BEGIN
    DECLARE done INT DEFAULT 0;
    DECLARE t_name VARCHAR(64);
    DECLARE t_type VARCHAR(64);
    DECLARE n_sessions INT;
    DECLARE cur CURSOR FOR
        SELECT TABLE_NAME, TABLE_TYPE
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = DATABASE()
          AND NOT (keep_geofences = 1 AND TABLE_NAME IN
                   ('geofences', 'geofence_purposes', 'geofence_purpose_types'));
    DECLARE CONTINUE HANDLER FOR NOT FOUND SET done = 1;

    -- Guard 1: right database.
    IF DATABASE() IS NULL OR DATABASE() <> confirm_db THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Refusing: connected database is not @confirm_db. Nothing dropped.';
    END IF;

    -- Guard 2: nothing else connected as this user.
    SELECT COUNT(*) INTO n_sessions
    FROM information_schema.PROCESSLIST
    WHERE USER = SUBSTRING_INDEX(CURRENT_USER(), '@', 1)
      AND ID <> CONNECTION_ID();
    IF n_sessions > 0 THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'Refusing: other sessions of this MySQL user are open (old app running?). Stop them. Nothing dropped.';
    END IF;

    -- Drop everything. Reads the list from information_schema, so tables an
    -- old version had and this one does not are removed too.
    SET FOREIGN_KEY_CHECKS = 0;
    OPEN cur;
    drop_loop: LOOP
        FETCH cur INTO t_name, t_type;
        IF done THEN LEAVE drop_loop; END IF;
        SET @ddl = CONCAT('DROP ', IF(t_type = 'VIEW', 'VIEW', 'TABLE'),
                          ' IF EXISTS `', DATABASE(), '`.`', t_name, '`');
        PREPARE stmt FROM @ddl;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END LOOP;
    CLOSE cur;
    SET FOREIGN_KEY_CHECKS = 1;
END //
DELIMITER ;

CALL st_clean_database(@confirm_db, @keep_geofences);
DROP PROCEDURE IF EXISTS st_clean_database;

-- Expect 0 (or 3 with @keep_geofences = 1).
SELECT COUNT(*) AS tables_left
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE();

-- Old stored routines, if any (MySQL cannot drop them from inside a
-- procedure). Drop each by hand: DROP PROCEDURE <name>; / DROP FUNCTION <name>;
SELECT ROUTINE_TYPE, ROUTINE_NAME
FROM information_schema.ROUTINES
WHERE ROUTINE_SCHEMA = DATABASE();
