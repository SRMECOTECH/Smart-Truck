# Local Trip ETL Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ingest local trips from the eTrans `tripDetailsTtaLocalReport` endpoint into the existing `tta_trips`/`tta_trip_gps` tables, stamped with a `s_trip_scope` column so every dashboard and KPI can filter and compare `ZONAL` vs `LOCAL`.

**Architecture:** Local trips land in the same tables as zonal trips, so the existing pandas analytics engine, geofence derivation, GPS retention and drill-down machinery all work unchanged. The local feed speaks a different key vocabulary, so a thin adapter renames its keys onto the canonical names `map_trip_row` already understands rather than introducing a second mapper that could drift. The local sync job lives in its own module with its own watermark, so a local failure never holds the zonal window.

**Tech Stack:** Python 3, FastAPI, pymysql (raw SQL, DictCursor), pandas, pytest, MySQL 8, React + TypeScript frontend.

**Spec:** `docs/superpowers/specs/2026-08-29-local-trip-etl-design.md`

## Global Constraints

- **No ORM for TTA tables.** `tta_trips`, `tta_trip_metrics`, `tta_trip_gps` are raw pymysql only. `backend/app/models/orm.py` covers the legacy Family-A schema and must not be extended here.
- **Migrations are raw `.sql` files** in `migrations/`, applied at startup by `backend/app/core/bootstrap.py`. There is no Alembic. The applier tolerates MySQL errnos `{1050, 1060, 1061, 1068, 1091, 1826}` so re-running is a no-op.
- **House migration pattern:** fresh installs get a column from the base `schema_tta.sql`; existing DBs get it from an `ALTER` file. Both must be written.
- **Upserts are `INSERT … ON DUPLICATE KEY UPDATE`** keyed on `i_trip_no`; GPS is `INSERT IGNORE` on `uq_gps_ping (i_trip_no, s_device_id, dt_message)`.
- **Scope values are exactly `'ZONAL'` and `'LOCAL'`** (uppercase). Column is `VARCHAR(10) NOT NULL DEFAULT 'ZONAL'`.
- **Phase one ingests closed trips only** (`tripStatus: 'C'`). Do not add `'O'` — see spec §11.
- **Local consignor id is `540`** (`TMS_LOCAL_CNR_ID`), injected because the local feed carries no `cnr_id`.
- **Never use `delivery_date` as a trip-end or GPS boundary.** It is date-only. Use `ata_time`.
- **Tests run from the repo root:** `python -m pytest backend/app/tests/... -q`. There is no `pytest.ini`. DB-touching tests take the `db_available` fixture from `backend/app/tests/conftest.py` so they skip cleanly without a DB.
- **There is no frontend test framework.** Frontend changes are verified by build + manual check.

---

## File Structure

| File | Responsibility | Action |
|---|---|---|
| `backend/app/services/tta_ingestion.py` | Parsers + feed→column mapping | Modify (Tasks 1, 2, 4, 6) |
| `backend/app/services/tta_local_adapter.py` | Local feed record → canonical vocabulary. One job. | Create (Task 5) |
| `backend/app/services/tta_local_sync.py` | Local fetch, GPS windowing, run orchestration | Create (Tasks 7, 8, 9) |
| `backend/app/services/tta_api_sync.py` | Shared request/auth/watermark/run-row helpers | Modify (Tasks 7, 9) |
| `migrations/add_trip_scope.sql` | ALTER for existing DBs | Create (Task 3) |
| `migrations/schema_tta.sql` | Base schema for fresh installs | Modify (Task 3) |
| `backend/app/core/bootstrap.py` | Migration apply order | Modify (Task 3) |
| `config/settings.py` | Local endpoint + schedule settings | Modify (Task 7) |
| `backend/app/services/tta_dashboard.py` | Analytics frame + filters | Modify (Task 10) |
| `backend/app/api/tta_dashboard.py` | Filter parsing | Modify (Task 10) |
| `backend/app/services/drilldown_catalog.py` | Advertised filter vocabulary | Modify (Task 10) |
| `frontend/src/services/ttaDashboard.ts` | Filter shape + query params | Modify (Task 11) |
| `frontend/src/components/tta/dashboard/FilterBar.tsx` | Filter UI | Modify (Task 11) |
| `backend/app/tests/test_local_trip_etl.py` | Local-ETL unit tests | Create (Task 1, extended by 2, 4, 5, 7, 8, 9) |
| `backend/app/tests/test_trip_scope.py` | Schema, guard and filter tests | Create (Task 3, extended by 6, 10) |

---

## Task 1: Word-form duration parser

The local feed sends `' 4 Hours 24 Minutes 34 Seconds'`. The existing `_DUR_RE` only matches colon form (`'1 Days 05:36'`) and `parse_duration_min` returns `None` on failure — indistinguishable from "upstream sent NA". That would silently null every local `transit_time` (483/529 rows) and `plant_vivo` (318/529).

**Files:**
- Modify: `backend/app/services/tta_ingestion.py:147-159`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `parse_duration_min(val) -> int | None` — unchanged signature, now also accepts the word form. Returns whole minutes, seconds truncated.

- [ ] **Step 1: Write the failing test**

Create `backend/app/tests/test_local_trip_etl.py`:

```python
"""Local trip feed (tripDetailsTtaLocalReport) parsing and adaptation.

The local feed speaks a different dialect from the zonal ttaReport feed:
word-form durations, embedded parenthesised codes, and its own key names.
Every test here pins a difference that would otherwise fail silently —
producing NULL columns or forked dimensions rather than an error.
"""
import logging

import pytest

from backend.app.services.tta_ingestion import parse_duration_min


class TestWordDurations:
    """The local feed's duration format. Seconds are truncated, not rounded."""

    @pytest.mark.parametrize("raw,expected", [
        (" 4 Hours 24 Minutes 34 Seconds", 264),
        (" 15 Hours 59 Minutes 22 Seconds", 959),
        (" 1 Hour 54 Minutes 51 Seconds", 114),      # singular "Hour"
        ("  10 Minutes 42 Seconds", 10),             # no hours component
        ("1 Day 2 Hours 30 Minutes 59 Seconds", 1590),
        ("45 Seconds", 0),                           # sub-minute is 0, not None
    ])
    def test_word_form_parses(self, raw, expected):
        assert parse_duration_min(raw) == expected

    @pytest.mark.parametrize("raw,expected", [
        ("1 Days 05:36", 1776),
        ("14:29", 869),
    ])
    def test_colon_form_still_parses(self, raw, expected):
        """Zonal regression: colon form must win when both could match."""
        assert parse_duration_min(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", "NA", "N/A", None])
    def test_blank_and_na_are_none(self, raw):
        assert parse_duration_min(raw) is None

    def test_unparseable_logs_a_warning(self, caplog):
        """A non-empty value we cannot read must be visible in logs, not silent.
        This is what makes a future upstream format change discoverable."""
        with caplog.at_level(logging.WARNING):
            assert parse_duration_min("about four hours") is None
        assert "Unparseable duration" in caplog.text

    def test_na_does_not_warn(self, caplog):
        """'NA' is a known sentinel, not a parse failure — it must stay quiet."""
        with caplog.at_level(logging.WARNING):
            parse_duration_min("NA")
        assert "Unparseable duration" not in caplog.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py -q`
Expected: FAIL — the six word-form cases return `None`, and `test_unparseable_logs_a_warning` finds no log line.

- [ ] **Step 3: Write minimal implementation**

In `backend/app/services/tta_ingestion.py`, replace the `_DUR_RE` block and `parse_duration_min`:

```python
_DUR_RE = re.compile(
    r"(?:(\d+)\s*Days?\s*)?(\d{1,3}):(\d{2})(?::(\d{2}))?", re.IGNORECASE
)

# The local feed (tripDetailsTtaLocalReport) writes durations as words rather
# than colons: ' 4 Hours 24 Minutes 34 Seconds'. Units are singular or plural
# and any component may be absent (' 10 Minutes 42 Seconds' has no hours).
_DUR_WORD_RE = re.compile(r"(\d+)\s*(Day|Hour|Minute|Second)s?\b", re.IGNORECASE)
_UNIT_MINUTES = {"day": 1440, "hour": 60, "minute": 1, "second": 0}


def _parse_duration_words(text: str):
    """' 1 Hour 54 Minutes 51 Seconds' -> 114. None when no unit is present.

    Seconds contribute 0: the column contract is whole minutes, and the colon
    parser already captures an optional seconds group without using it.
    """
    parts = _DUR_WORD_RE.findall(text)
    if not parts:
        return None
    return sum(int(n) * _UNIT_MINUTES[u.lower()] for n, u in parts)


def parse_duration_min(val):
    """'1 Days 05:36' -> 1776 ; '14:29' -> 869 ;
    ' 4 Hours 24 Minutes 34 Seconds' -> 264 ; None-safe.

    Colon form is tried first: '1 Days 05:36' contains the word 'Days' and
    would otherwise parse as 1440 by the word rule, losing the 05:36.
    """
    v = clean(val)
    if v is None:
        return None
    m = _DUR_RE.search(str(v))
    if m:
        days = int(m.group(1) or 0)
        hours, minutes = int(m.group(2)), int(m.group(3))
        return days * 1440 + hours * 60 + minutes
    words = _parse_duration_words(str(v))
    if words is not None:
        return words
    # Non-empty but unreadable. clean() has already nulled NA/N-A/blank, so
    # reaching here means the upstream format changed — say so out loud.
    logger.warning("Unparseable duration: %r", val)
    return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py -q`
Expected: PASS

Then confirm no zonal regression:
Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_ingestion.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: parse word-form durations from the local trip feed"
```

---

## Task 2: Embedded-code splitter

Local sends `"CRM BARA ( C036 ) "` where zonal stores `"CRM BARA"`. Stored raw, that forks one lane into two with no error anywhere. All four code-bearing fields parse 529/529 in the reference sample.

**Files:**
- Modify: `backend/app/services/tta_ingestion.py` (add after `parse_float`)
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `clean()` from the same module.
- Produces: `split_code(val) -> tuple[str | None, str | None]` returning `(name, code)`. `code` is `None` when there is no trailing parenthesised group.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
from backend.app.services.tta_ingestion import split_code


class TestSplitCode:
    """Local dimension strings carry their code inline: 'Name ( CODE )'."""

    @pytest.mark.parametrize("raw,name,code", [
        ("SIDHU TRAILOR SERVICE ( 0000015806 ) ", "SIDHU TRAILOR SERVICE", "0000015806"),
        ("CRM Complex Bara ( 0000604628 ) ", "CRM Complex Bara", "0000604628"),
        ("CRM BARA ( C036 ) ", "CRM BARA", "C036"),
        ("Hot Strip Mill ( 067 ) ", "Hot Strip Mill", "067"),
        ("LD3&TSCR Plant ( 062 ) ", "LD3&TSCR Plant", "062"),
    ])
    def test_splits_name_and_code(self, raw, name, code):
        assert split_code(raw) == (name, code)

    def test_no_code_returns_name_only(self):
        """Zonal-style plain values must survive untouched."""
        assert split_code("TATA STEEL-JSR") == ("TATA STEEL-JSR", None)

    def test_name_containing_parentheses(self):
        """The trailing group is the code; earlier parentheses belong to the name."""
        assert split_code("ACME (India) Pvt Ltd ( 0000012345 )") == (
            "ACME (India) Pvt Ltd", "0000012345")

    @pytest.mark.parametrize("raw", [None, "", "   ", "NA"])
    def test_blank_is_none_pair(self, raw):
        assert split_code(raw) == (None, None)

    def test_destination_name_matches_zonal_form(self):
        """The whole point: the split name must equal what zonal stores, or the
        same physical lane appears twice in every lane KPI."""
        assert split_code("CRM BARA ( C036 ) ")[0] == "CRM BARA"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestSplitCode -q`
Expected: FAIL with `ImportError: cannot import name 'split_code'`

- [ ] **Step 3: Write minimal implementation**

In `backend/app/services/tta_ingestion.py`, after `parse_float`:

```python
# The local feed glues a code into its dimension strings, padded:
#   'SIDHU TRAILOR SERVICE ( 0000015806 ) '  ->  name + transporter code
#   'CRM BARA ( C036 ) '                     ->  name + destination code
# Zonal stores the bare name, so the code MUST be split off at ingest. Stored
# raw, 'CRM BARA ( C036 )' would sit beside zonal's 'CRM BARA' and silently
# fork one lane into two across every lane KPI.
# [^()] rather than [^)] so a name containing its own parentheses is kept whole.
_CODE_RE = re.compile(r"^(.*?)\s*\(\s*([^()]+?)\s*\)\s*$")


def split_code(val):
    """'CRM BARA ( C036 ) ' -> ('CRM BARA', 'C036') ; 'PLAIN' -> ('PLAIN', None)."""
    v = clean(val)
    if v is None:
        return None, None
    m = _CODE_RE.match(str(v))
    if not m:
        return str(v), None
    return (m.group(1).strip() or None), (m.group(2).strip() or None)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_ingestion.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: split embedded codes out of local feed dimension strings"
```

---

## Task 3: Schema — trip scope and local-only columns

`DEFAULT 'ZONAL'` backfills the existing 5,882 rows in place. That is the "mark existing trips as zonal" half of the requirement, done by the migration itself with no separate backfill step to forget.

**Files:**
- Create: `migrations/add_trip_scope.sql`
- Modify: `migrations/schema_tta.sql` (`tta_trips` and `tta_trip_metrics` CREATE blocks)
- Modify: `backend/app/core/bootstrap.py:101-124`
- Test: `backend/app/tests/test_trip_scope.py`

**Interfaces:**
- Consumes: nothing.
- Produces: columns `tta_trips.s_trip_scope`, `.s_load_plant`, `.s_load_plant_code`, `.s_dest_node_code`, `.s_cne_code`, `.i_ext_geo_id`; `tta_trip_metrics.s_ship_to_address`.

- [ ] **Step 1: Write the failing test**

Create `backend/app/tests/test_trip_scope.py`:

```python
"""Trip scope column: the ZONAL/LOCAL dimension every KPI filters on.

The migration's DEFAULT is load-bearing — it is what marks the pre-existing
zonal trips, so there is no separate backfill step that could be skipped.
"""
import pytest

from backend.app.core.database import get_connection

TRIP_COLS = ["s_trip_scope", "s_load_plant", "s_load_plant_code",
             "s_dest_node_code", "s_cne_code", "i_ext_geo_id"]


@pytest.fixture
def conn(db_available):
    c = get_connection()
    yield c
    c.close()


def _columns(conn, table):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COLUMN_NAME, COLUMN_DEFAULT, IS_NULLABLE, DATA_TYPE "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (table,))
        return {r["COLUMN_NAME"]: r for r in cur.fetchall()}


def test_trip_scope_columns_exist(conn):
    cols = _columns(conn, "tta_trips")
    for name in TRIP_COLS:
        assert name in cols, f"{name} missing from tta_trips"


def test_ship_to_address_exists(conn):
    assert "s_ship_to_address" in _columns(conn, "tta_trip_metrics")


def test_scope_defaults_to_zonal_and_is_not_null(conn):
    col = _columns(conn, "tta_trips")["s_trip_scope"]
    assert col["IS_NULLABLE"] == "NO"
    assert col["COLUMN_DEFAULT"] == "ZONAL"


def test_every_existing_trip_is_marked(conn):
    """No row may be left without a scope — an unscoped row would vanish from
    every scope-filtered KPI without appearing in either bucket."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope IS NULL "
                    "OR s_trip_scope NOT IN ('ZONAL','LOCAL')")
        assert cur.fetchone()["n"] == 0


def test_scope_index_exists(conn):
    with conn.cursor() as cur:
        cur.execute("SHOW INDEX FROM tta_trips WHERE Key_name = 'idx_tta_trips_scope'")
        assert cur.fetchall(), "idx_tta_trips_scope missing"


def test_migration_is_idempotent(conn):
    """bootstrap swallows duplicate-column/-key errnos, so a second apply is a
    no-op. Re-running the whole file must not raise."""
    from backend.app.core.bootstrap import _apply_sql_file
    _apply_sql_file(conn, "add_trip_scope.sql")
    _apply_sql_file(conn, "add_trip_scope.sql")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_trip_scope.py -q`
Expected: FAIL — `s_trip_scope missing from tta_trips`

- [ ] **Step 3a: Create the ALTER migration**

Create `migrations/add_trip_scope.sql`:

```sql
-- ============================================================
-- tta_trips.s_trip_scope — which upstream feed a trip came from.
--
-- 'ZONAL' = /vehicle/track/ttaReport          (closed trips, windowed)
-- 'LOCAL' = /vehicle/track/tripDetailsTtaLocalReport
--
-- Provenance, not a business rule: the two endpoints are disjoint by
-- construction, so the value is decided once at ingest and never recomputed.
--
-- NOT NULL DEFAULT 'ZONAL' is deliberate — it marks every pre-existing row as
-- the migration runs, so there is no separate backfill step to forget. A NULL
-- scope would make a trip vanish from every scope-filtered KPI without turning
-- up in either bucket.
--
-- Note this is NOT c_trip_type. That column is upstream passthrough (mapped
-- straight from a feed key of the same name in tta_ingestion.map_trip_row);
-- writing an app-derived value there would leave it provider-owned for some
-- rows and app-owned for others.
--
-- The remaining columns are local-feed fields with no existing home. The rest
-- of the local payload already maps onto tta_trip_metrics: transit_time,
-- plant_vivo, delivery_date, material_desc and consignee_pin all have columns.
--
-- i_ext_geo_id is eTrans's OWN destination-fence id (observed 669..1224). It
-- does NOT reference geofences.i_fence_id, which is a local AUTO_INCREMENT —
-- 0 of 8 sampled values matched. Hence 'ext', and hence no foreign key.
--
-- Each ALTER is a separate statement on purpose: the bootstrap applier splits
-- on ';' and its errno tolerance (1060 duplicate column, 1061 duplicate key)
-- is per-statement. One combined ALTER would abort entirely if any single
-- column already existed. Fresh installs get these columns from schema_tta.sql.
-- ============================================================

ALTER TABLE tta_trips
    ADD COLUMN s_trip_scope      VARCHAR(10)  NOT NULL DEFAULT 'ZONAL' AFTER s_trip_type_desc;

ALTER TABLE tta_trips
    ADD COLUMN s_load_plant      VARCHAR(255) NULL AFTER s_org_node_name;

ALTER TABLE tta_trips
    ADD COLUMN s_load_plant_code VARCHAR(20)  NULL AFTER s_load_plant;

ALTER TABLE tta_trips
    ADD COLUMN s_dest_node_code  VARCHAR(20)  NULL AFTER s_dest_node_name;

ALTER TABLE tta_trips
    ADD COLUMN s_cne_code        VARCHAR(50)  NULL AFTER s_cne_name;

ALTER TABLE tta_trips
    ADD COLUMN i_ext_geo_id      INT          NULL AFTER s_final_dest;

CREATE INDEX idx_tta_trips_scope ON tta_trips (s_trip_scope, dt_trip_start);

ALTER TABLE tta_trip_metrics
    ADD COLUMN s_ship_to_address VARCHAR(500) NULL AFTER i_cne_pin;
```

- [ ] **Step 3b: Add the same columns to the base schema**

In `migrations/schema_tta.sql`, in the `tta_trips` CREATE, replace the trip-typing block:

```sql
    -- Trip typing
    c_trip_type VARCHAR(20),
    s_trip_type_desc VARCHAR(100),
    -- Which upstream feed this trip came from: 'ZONAL' | 'LOCAL'. See
    -- migrations/add_trip_scope.sql for why this is not c_trip_type.
    s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL',
```

Replace the origin/destination block:

```sql
    -- Origin / destination
    i_org_node_no INT,
    s_org_node_name VARCHAR(255),
    s_load_plant VARCHAR(255),          -- local feed: 'Hot Strip Mill'
    s_load_plant_code VARCHAR(20),      -- local feed: '067'
    i_dest_node_no INT,
    s_dest_node_name VARCHAR(255),
    s_dest_node_code VARCHAR(20),       -- local feed: 'C036'
    s_final_dest VARCHAR(255),
    i_ext_geo_id INT,                   -- eTrans's fence id; NOT geofences.i_fence_id
```

Add the consignee code next to `s_cne_name`:

```sql
    s_cne_name VARCHAR(255),
    s_cne_code VARCHAR(50),             -- local feed: '0000604628'
```

Add to the index list:

```sql
    INDEX idx_tta_trips_scope (s_trip_scope, dt_trip_start),
```

In the `tta_trip_metrics` CREATE, after `i_cne_pin INT,`:

```sql
    s_ship_to_address VARCHAR(500),
```

- [ ] **Step 3c: Register the migration**

In `backend/app/core/bootstrap.py`, add to the `results` list after the `schema_geofence.sql` entry:

```python
            # Trip scope (ZONAL/LOCAL) + the local feed's own columns. Must run
            # after schema_tta.sql. The DEFAULT marks every existing row as
            # ZONAL as it applies, so no backfill step exists to be skipped.
            _apply_sql_file(conn, "add_trip_scope.sql"),
```

- [ ] **Step 4: Apply and run tests**

Run: `python -c "import sys; sys.path.insert(0,'.'); from backend.app.core.bootstrap import bootstrap_database; print(bootstrap_database())"`
Expected: completes without error

Run: `python -m pytest backend/app/tests/test_trip_scope.py -q`
Expected: PASS — including `test_every_existing_trip_is_marked` showing all 5,882 rows now read `ZONAL`

- [ ] **Step 5: Commit**

```bash
git add migrations/add_trip_scope.sql migrations/schema_tta.sql backend/app/core/bootstrap.py backend/app/tests/test_trip_scope.py
git commit -m "feat: add s_trip_scope and local-feed columns to tta_trips"
```

---

## Task 4: Teach the column mappers the new fields

**Files:**
- Modify: `backend/app/services/tta_ingestion.py` — `map_trip_row` and `map_metrics_row`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `clean`, `parse_int` from the same module.
- Produces: `map_trip_row` now emits `s_trip_scope`, `s_load_plant`, `s_load_plant_code`, `s_dest_node_code`, `s_cne_code`, `i_ext_geo_id`. `map_metrics_row` now emits `s_ship_to_address` and reads `consignee_pin` as well as `cne_pin`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
from backend.app.services.tta_ingestion import map_metrics_row, map_trip_row


class TestMapperNewColumns:

    def test_scope_defaults_to_zonal(self):
        """A zonal record carries no scope key; it must still be stamped."""
        row = map_trip_row({"trip_no": 29000001})
        assert row["s_trip_scope"] == "ZONAL"

    def test_scope_is_taken_when_supplied(self):
        row = map_trip_row({"trip_no": 767942, "s_trip_scope": "LOCAL"})
        assert row["s_trip_scope"] == "LOCAL"

    def test_new_dimension_columns_map(self):
        row = map_trip_row({
            "trip_no": 767942,
            "load_plant": "Hot Strip Mill", "load_plant_code": "067",
            "dest_node_code": "C036", "cne_code": "0000604628",
            "geo_id": 669,
        })
        assert row["s_load_plant"] == "Hot Strip Mill"
        assert row["s_load_plant_code"] == "067"
        assert row["s_dest_node_code"] == "C036"
        assert row["s_cne_code"] == "0000604628"
        assert row["i_ext_geo_id"] == 669

    def test_geo_id_zero_is_null(self):
        """0 is the feed's 'no fence' sentinel (228/529 rows) — not fence 0."""
        assert map_trip_row({"trip_no": 1, "geo_id": 0})["i_ext_geo_id"] is None

    def test_metrics_ship_to_address_and_pin(self):
        m = map_metrics_row({"consignee_pin": 831009,
                             "ship_to_address": "CRM Complex Bara, Bara Road"}, 767942)
        assert m["i_cne_pin"] == 831009
        assert m["s_ship_to_address"] == "CRM Complex Bara, Bara Road"

    def test_metrics_still_reads_zonal_cne_pin(self):
        assert map_metrics_row({"cne_pin": 832108}, 1)["i_cne_pin"] == 832108
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestMapperNewColumns -q`
Expected: FAIL with `KeyError: 's_trip_scope'`

- [ ] **Step 3: Write minimal implementation**

In `map_trip_row`, after the `s_trip_type_desc` entry:

```python
        # Which feed this came from. Defaults to ZONAL so the long-standing
        # ttaReport path needs no change and no record can arrive unstamped.
        "s_trip_scope": clean(g("s_trip_scope")) or "ZONAL",
```

After the `s_org_node_name` entry:

```python
        "s_load_plant": clean(g("load_plant", "s_load_plant")),
        "s_load_plant_code": clean(g("load_plant_code", "s_load_plant_code")),
```

After the `s_dest_node_name` entry:

```python
        "s_dest_node_code": clean(g("dest_node_code", "s_dest_node_code")),
```

After the `s_final_dest` entry:

```python
        # eTrans's own destination-fence id. 0 means "no fence" (228/529 in the
        # reference day), and clean() does not null a numeric 0, so it is
        # normalised here. Not a FK to geofences — see add_trip_scope.sql.
        "i_ext_geo_id": (parse_int(g("geo_id", "i_ext_geo_id")) or None),
```

After the `s_cne_name` entry:

```python
        "s_cne_code": clean(g("cne_code", "s_cne_code")),
```

In `map_metrics_row`, change the pin line and add the address:

```python
        "i_cne_pin": parse_int(g("cne_pin", "consignee_pin")),
        "s_ship_to_address": clean(g("ship_to_address")),
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_ingestion.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: map trip scope and local-feed columns in the ingest mappers"
```

---

## Task 5: The local feed adapter

The local payload uses different key names for seven fields. Feeding it to `map_trip_row` raw produces rows where everything but booking and start is NULL — silently. This adapter renames onto the canonical vocabulary rather than adding a second mapper that could drift from the first.

**Files:**
- Create: `backend/app/services/tta_local_adapter.py`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `split_code` (Task 2), `clean` from `tta_ingestion`.
- Produces: `normalize_local_trip(raw: dict, status: str = "C", cnr_id: int | None = None) -> dict`; constants `LOCAL_SCOPE = "LOCAL"`, `ZONAL_SCOPE = "ZONAL"`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
from backend.app.services.tta_local_adapter import normalize_local_trip

# Verbatim row from tripDetailsTtaLocalReport, 2026-08-28 window.
LOCAL_ROW = {
    "trip_no": 767942, "vehicle_no": "JH05DG1903", "vehicle_type": "TRAILER",
    "consigner_name": "TATA STEEL-JSR", "origin": "JAMSHEDPUR",
    "load_plant": "Hot Strip Mill ( 067 ) ",
    "dt_booking": "28-Aug-2026 18:37:00", "dt_trip_start": "28-Aug-2026 18:37:00",
    "plant_vivo": "   ", "transporter": "SIDHU TRAILOR SERVICE ( 0000015806 ) ",
    "consignee": "CRM Complex Bara ( 0000604628 ) ",
    "destination": "CRM BARA ( C036 ) ", "eta_time": "29-Aug-2026 18:37:00",
    "ata_time": "NA", "transit_time": " 4 Hours 24 Minutes 34 Seconds",
    "close_reason": "TRIP CLOSED BY NEXT UPLOAD", "device_id": "0867440062083753",
    "driver_name": "N/A", "driver_mobile_no": "N/A",
    "delivery_date": "28-Aug-2026 18:37:00", "card_no": "JH05DG1903",
    "invoice_no": "1215419880", "material_desc": None,
    "ship_to_address": "CRM Complex Bara, Bara Road- Agrico,JAMSHEDPUR",
    "consignee_pin": 831009, "geo_id": 669,
}


class TestNormalizeLocalTrip:

    def test_renamed_keys_reach_canonical_names(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["consignor"] == "TATA STEEL-JSR"
        assert n["asset_type"] == "TRAILER"
        assert n["eta"] == "29-Aug-2026 18:37:00"
        assert n["trip_closed_reason"] == "TRIP CLOSED BY NEXT UPLOAD"
        assert n["driver_no"] == "N/A"
        assert n["booking_date"] == "28-Aug-2026 18:37:00"
        assert n["dept_date"] == "28-Aug-2026 18:37:00"

    def test_codes_are_split_out(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["transporter"] == "SIDHU TRAILOR SERVICE"
        assert n["trans_code"] == "0000015806"
        assert n["destination"] == "CRM BARA"
        assert n["dest_node_code"] == "C036"
        assert n["consignee"] == "CRM Complex Bara"
        assert n["cne_code"] == "0000604628"
        assert n["load_plant"] == "Hot Strip Mill"
        assert n["load_plant_code"] == "067"

    def test_scope_and_injected_fields(self):
        n = normalize_local_trip(LOCAL_ROW, status="C", cnr_id=540)
        assert n["s_trip_scope"] == "LOCAL"
        assert n["cnr_id"] == 540
        assert n["trip_status"] == "Close"

    def test_open_status_maps_to_open(self):
        assert normalize_local_trip(LOCAL_ROW, status="O")["trip_status"] == "Open"

    def test_ata_is_trip_end_not_delivery_date(self):
        """delivery_date is date-only; using it as a close stamp would put the
        trip end before the truck arrived."""
        arrived = {**LOCAL_ROW, "ata_time": "28-Aug-2026 23:01:34"}
        n = normalize_local_trip(arrived)
        assert n["ata"] == "28-Aug-2026 23:01:34"
        assert n["trip_closing_dt"] == "28-Aug-2026 23:01:34"

    def test_na_ata_leaves_both_stamps_unset(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["ata"] is None
        assert n["trip_closing_dt"] is None

    def test_delivery_date_is_preserved_but_not_a_stamp(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["delivery_date"] == "28-Aug-2026 18:37:00"

    def test_metrics_keys_pass_through_to_the_metrics_mapper(self):
        """transit_time / plant_vivo / material_desc already share their names
        with the zonal feed, so they must survive normalisation unrenamed."""
        m = map_metrics_row(normalize_local_trip(LOCAL_ROW), 767942)
        assert m["i_transit_time_min"] == 264
        assert m["s_ship_to_address"].startswith("CRM Complex Bara")
        assert m["i_cne_pin"] == 831009

    def test_round_trip_through_map_trip_row(self):
        row = map_trip_row(normalize_local_trip(LOCAL_ROW, cnr_id=540))
        assert row["i_trip_no"] == 767942
        assert row["s_trip_scope"] == "LOCAL"
        assert row["s_dest_node_name"] == "CRM BARA"     # not 'CRM BARA ( C036 )'
        assert row["i_trans_id"] == "0000015806"
        assert row["s_asset_id"] == "JH05DG1903"
        assert row["i_cnr_id"] == 540
        assert row["s_driver_name"] is None              # 'N/A' is a sentinel
        assert row["i_ext_geo_id"] == 669
        assert row["c_trip_status"] == "Close"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestNormalizeLocalTrip -q`
Expected: FAIL with `ModuleNotFoundError: backend.app.services.tta_local_adapter`

- [ ] **Step 3: Write minimal implementation**

Create `backend/app/services/tta_local_adapter.py`:

```python
"""Local trip feed -> canonical TTA vocabulary.

The local report (/vehicle/track/tripDetailsTtaLocalReport) returns the same
kind of record as the zonal ttaReport feed but names seven fields differently
and glues codes into four dimension strings. Rather than a second mapper that
could drift from map_trip_row, this module renames the local record onto the
names map_trip_row and map_metrics_row already understand, and lets them do
the work.

Two things are decided here and nowhere else:

  * `ata_time` is the arrival AND the close stamp. The feed's `delivery_date`
    is date-only (318/529 rows sit at exactly 00:00:00) and reads midnight of
    the delivery day, hours before the truck actually arrived.
  * The parenthesised code is split off every dimension string, so a local
    destination stores as 'CRM BARA' — byte-identical to what the zonal feed
    stores — instead of forking the lane.
"""
from backend.app.services.tta_ingestion import clean, split_code

LOCAL_SCOPE = "LOCAL"
ZONAL_SCOPE = "ZONAL"

# The report is requested with a single-letter status; tta_trips stores the
# same words the zonal feed sends.
_STATUS_WORDS = {"C": "Close", "O": "Open"}

# local feed key -> canonical key that map_trip_row/map_metrics_row read.
# Keys not listed here already match (trip_no, vehicle_no, origin, device_id,
# driver_name, card_no, invoice_no, transit_time, plant_vivo, material_desc,
# delivery_date, ship_to_address, consignee_pin, geo_id).
_RENAMES = {
    "consigner_name": "consignor",
    "vehicle_type": "asset_type",
    "eta_time": "eta",
    "close_reason": "trip_closed_reason",
    "driver_mobile_no": "driver_no",
    "dt_booking": "booking_date",
    "dt_trip_start": "dept_date",
}

# local field -> (canonical name key, canonical code key)
_CODED = {
    "transporter": ("transporter", "trans_code"),
    "consignee": ("consignee", "cne_code"),
    "destination": ("destination", "dest_node_code"),
    "load_plant": ("load_plant", "load_plant_code"),
}


def normalize_local_trip(raw: dict, status: str = "C",
                         cnr_id: int | None = None) -> dict:
    """One tripDetailsTtaLocalReport record -> a dict the canonical mappers read.

    Every key not renamed or split passes through untouched, so map_metrics_row
    still finds transit_time/plant_vivo/etc. and raw_json keeps the original.
    """
    out = dict(raw or {})

    for local_key, canonical in _RENAMES.items():
        if local_key in out:
            out[canonical] = out.pop(local_key)

    for local_key, (name_key, code_key) in _CODED.items():
        if local_key in raw:
            name, code = split_code(raw.get(local_key))
            out[name_key] = name
            out[code_key] = code

    # ata_time is the arrival and the close stamp. Local has no equivalent of
    # zonal's trip_closing_dt, and delivery_date must never stand in for it.
    ata = clean(raw.get("ata_time"))
    out["ata"] = ata
    out["trip_closing_dt"] = ata
    out.pop("ata_time", None)

    out["s_trip_scope"] = LOCAL_SCOPE
    out["trip_status"] = _STATUS_WORDS.get((status or "").strip().upper(), status)
    if cnr_id is not None:
        out["cnr_id"] = cnr_id
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_local_adapter.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: adapter mapping the local trip feed onto canonical keys"
```

---

## Task 6: Ingest scope guard

Local and zonal trip numbers come from separate upstream sequences (~767k vs ~29M) and cannot collide for roughly 126 years at the observed rate. `i_trip_no` is a bare PK with nothing enforcing that, so a collision would silently overwrite one feed's trip with the other's. This makes it loud without stopping a 529-trip window.

**Files:**
- Modify: `backend/app/services/tta_ingestion.py` — `ingest_blocks`
- Test: `backend/app/tests/test_trip_scope.py`

**Interfaces:**
- Consumes: `map_trip_row` output (Task 4).
- Produces: `ingest_blocks` summary gains a `scope_conflicts: int` key; conflicting blocks are skipped and appended to `summary["errors"]`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_trip_scope.py`:

```python
class TestScopeGuard:
    """A trip number may not change scope. The two upstream sequences are far
    apart today, but nothing in the schema enforces it, and a silent overwrite
    would destroy one feed's row."""

    def test_conflicting_scope_is_skipped_not_overwritten(self, conn):
        from backend.app.services.tta_ingestion import ingest_blocks

        trip_no = 999999999
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
            cur.execute(
                "INSERT INTO tta_trips (i_trip_no, s_trip_scope, s_asset_id) "
                "VALUES (%s, 'ZONAL', 'TESTVEH')", (trip_no,))
        conn.commit()
        try:
            summary = ingest_blocks(conn, [{
                "vehicle": "OTHERVEH",
                "trip": {"trip_no": trip_no, "vehicle_no": "OTHERVEH",
                         "s_trip_scope": "LOCAL"},
                "gps": [],
            }], refresh_waypoint_registry=False)

            assert summary["scope_conflicts"] == 1
            assert any("scope" in e.lower() for e in summary["errors"])

            with conn.cursor() as cur:
                cur.execute("SELECT s_trip_scope, s_asset_id FROM tta_trips "
                            "WHERE i_trip_no = %s", (trip_no,))
                row = cur.fetchone()
            assert row["s_trip_scope"] == "ZONAL"
            assert row["s_asset_id"] == "TESTVEH", "the existing row was overwritten"
        finally:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
            conn.commit()

    def test_same_scope_still_upserts(self, conn):
        """The guard must not block a normal re-sync of the same trip."""
        from backend.app.services.tta_ingestion import ingest_blocks

        trip_no = 999999998
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
        conn.commit()
        try:
            for vehicle in ("VEH1", "VEH2"):
                summary = ingest_blocks(conn, [{
                    "vehicle": vehicle,
                    "trip": {"trip_no": trip_no, "vehicle_no": vehicle},
                    "gps": [],
                }], refresh_waypoint_registry=False)
                assert summary["scope_conflicts"] == 0
            with conn.cursor() as cur:
                cur.execute("SELECT s_asset_id FROM tta_trips WHERE i_trip_no = %s",
                            (trip_no,))
                assert cur.fetchone()["s_asset_id"] == "VEH2"
        finally:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
            conn.commit()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_trip_scope.py::TestScopeGuard -q`
Expected: FAIL with `KeyError: 'scope_conflicts'`

- [ ] **Step 3: Write minimal implementation**

In `ingest_blocks`, add the counter to the summary dict:

```python
    summary = {"trips_upserted": 0, "consignors_upserted": 0,
               "gps_inserted": 0, "gps_skipped": 0,
               "legacy_trips_synced": 0, "scope_conflicts": 0, "errors": []}
```

Inside the block loop, immediately after the `if trip_no is None: … continue` guard:

```python
                # A trip number may not change feed. The zonal and local
                # sequences are ~28M apart so this should never fire, but
                # i_trip_no is a bare PK and an upsert would silently destroy
                # the other feed's row. Skip the block, keep the run going —
                # one anomaly must not stop a 500-trip window, and must not
                # pass unnoticed either.
                cur.execute("SELECT s_trip_scope FROM tta_trips WHERE i_trip_no = %s",
                            (trip_no,))
                existing = cur.fetchone()
                if existing and existing["s_trip_scope"] != trip_row["s_trip_scope"]:
                    msg = (f"Trip {trip_no} skipped: scope conflict "
                           f"({existing['s_trip_scope']} stored, "
                           f"{trip_row['s_trip_scope']} incoming)")
                    logger.error(msg)
                    summary["scope_conflicts"] += 1
                    summary["errors"].append(msg)
                    continue
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_ingestion.py backend/app/tests/test_trip_scope.py
git commit -m "feat: refuse to overwrite a trip whose scope changed"
```

---

## Task 7: Settings and the local fetch call

**Files:**
- Modify: `config/settings.py` (after `TMS_WAYPOINT_REFRESH_HOURS`)
- Modify: `.env.deploy.example`
- Modify: `backend/app/services/tta_api_sync.py` — watermark helpers
- Create: `backend/app/services/tta_local_sync.py`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `_request` and `_url` from `tta_api_sync`.
- Produces: `fetch_local_trips(from_dt, to_dt, status="C") -> list[dict]`; constants `CLOSED = "C"`, `OPEN = "O"`; settings `TMS_LOCAL_TRIP_ENDPOINT`, `TMS_LOCAL_TRIP_DATE_FORMAT`, `TMS_LOCAL_CNR_ID`, `TMS_LOCAL_SYNC_ENABLED`, `TMS_LOCAL_SYNC_INTERVAL_MINUTES`, `TMS_LOCAL_SYNC_LOOKBACK_MINUTES`; `tta_api_sync.LOCAL_WATERMARK_KEY`; `get_watermark(conn, key=…)` / `set_watermark(conn, ts, key=…)`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
from datetime import datetime
from unittest.mock import patch


class TestFetchLocalTrips:

    def test_posts_the_documented_payload(self):
        from backend.app.services import tta_local_sync as ls

        with patch.object(ls, "_request", return_value=[]) as req:
            ls.fetch_local_trips(datetime(2026, 8, 28), datetime(2026, 8, 29), "C")

        method, url = req.call_args[0][0], req.call_args[0][1]
        payload = req.call_args[1]["json"]
        assert method == "POST"
        assert url.endswith("/vehicle/track/tripDetailsTtaLocalReport")
        assert payload == {"fromDate": "2026-08-28 00:00",
                           "toDate": "2026-08-29 00:00",
                           "tripStatus": "C"}

    def test_non_list_response_is_empty(self):
        """A dict error envelope must not be mistaken for trips."""
        from backend.app.services import tta_local_sync as ls
        with patch.object(ls, "_request", return_value={"error": "nope"}):
            assert ls.fetch_local_trips(datetime(2026, 8, 28),
                                        datetime(2026, 8, 29)) == []


class TestWatermarkKeys:

    def test_local_and_zonal_watermarks_are_separate(self, db_available):
        from backend.app.core.database import get_connection
        from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY,
                                                       WATERMARK_KEY,
                                                       get_watermark, set_watermark)
        assert LOCAL_WATERMARK_KEY != WATERMARK_KEY
        conn = get_connection()
        try:
            zonal_before = get_watermark(conn)
            stamp = datetime(2026, 1, 2, 3, 4, 5)
            set_watermark(conn, stamp, key=LOCAL_WATERMARK_KEY)
            assert get_watermark(conn, key=LOCAL_WATERMARK_KEY) == stamp
            assert get_watermark(conn) == zonal_before, "local moved the zonal watermark"
        finally:
            conn.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestFetchLocalTrips -q`
Expected: FAIL with `ModuleNotFoundError: backend.app.services.tta_local_sync`

- [ ] **Step 3a: Add settings**

In `config/settings.py`, after `TMS_WAYPOINT_REFRESH_HOURS`:

```python
    # --- Local trips (a second eTrans feed) ---
    # POST {base}{TMS_LOCAL_TRIP_ENDPOINT} with a JSON body
    # {fromDate, toDate, tripStatus} where tripStatus is 'C' (closed) or 'O'
    # (open); returns a flat array. Unlike the zonal ttaReport there is no
    # entity in the path or body — the feed is scoped by the credentials.
    TMS_LOCAL_TRIP_ENDPOINT: str = os.getenv(
        "TMS_LOCAL_TRIP_ENDPOINT", "/vehicle/track/tripDetailsTtaLocalReport")
    # The upstream accepts non-zero-padded dates ('2026-8-28 0:0') but returns
    # an identical result for the padded form, which strftime can produce
    # portably on Windows. Verified 529 == 529 rows on the 2026-08-28 window.
    TMS_LOCAL_TRIP_DATE_FORMAT: str = os.getenv(
        "TMS_LOCAL_TRIP_DATE_FORMAT", "%Y-%m-%d %H:%M")
    # The local feed carries no consignor id; every row observed belongs to
    # entity 540 (TATA STEEL), matching the zonal feed's only consignor.
    TMS_LOCAL_CNR_ID: int = int(os.getenv("TMS_LOCAL_CNR_ID", "540"))
    # Ships DISABLED. The local feed runs ~529 closed trips/day against the
    # zonal feed's 5,882 total, and GPS is one request per trip — enable only
    # after a supervised backfill has shown the memory profile is sane.
    TMS_LOCAL_SYNC_ENABLED: bool = os.getenv("TMS_LOCAL_SYNC_ENABLED", "0") == "1"
    TMS_LOCAL_SYNC_INTERVAL_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_INTERVAL_MINUTES", "60"))
    TMS_LOCAL_SYNC_LOOKBACK_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_LOOKBACK_MINUTES", "180"))
```

In `.env.deploy.example`, alongside the other `TMS_` entries:

```
# --- Local trip feed (second eTrans report) ---
TMS_LOCAL_TRIP_ENDPOINT=/vehicle/track/tripDetailsTtaLocalReport
TMS_LOCAL_CNR_ID=540
# Leave at 0 until a supervised backfill has run — ~529 trips/day, one GPS
# request each.
TMS_LOCAL_SYNC_ENABLED=0
TMS_LOCAL_SYNC_INTERVAL_MINUTES=60
TMS_LOCAL_SYNC_LOOKBACK_MINUTES=180
```

- [ ] **Step 3b: Parameterise the watermark helpers**

In `backend/app/services/tta_api_sync.py`, next to `WATERMARK_KEY`:

```python
# The local feed keeps its own watermark so a local GPS failure never holds the
# zonal window (and vice versa).
LOCAL_WATERMARK_KEY = "tta_api_sync_local"
```

Change both signatures, keeping the default so every existing call site is unaffected:

```python
def get_watermark(conn, key: str = WATERMARK_KEY) -> datetime | None:
    with conn.cursor() as cur:
        cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (key,))
```

```python
def set_watermark(conn, ts: datetime, key: str = WATERMARK_KEY) -> None:
    payload = json.dumps({"last_synced": ts.isoformat()})
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)",
            (key, payload),
        )
    conn.commit()
```

- [ ] **Step 3c: Create the local sync module**

Create `backend/app/services/tta_local_sync.py`:

```python
"""Local trip sync — the second eTrans feed.

Mirrors tta_api_sync's shape (fetch trips, fetch each trip's GPS, ingest in
bounded batches, advance a watermark) but against
/vehicle/track/tripDetailsTtaLocalReport, which differs in three ways:

  * one flat report for the whole account, not one POST per entity;
  * a fromDate/toDate window carrying a time, not a bare date;
  * ~529 closed trips a day, roughly two orders of magnitude more than the
    zonal feed — so this module never uses the unbounded fetch_blocks().
"""
import logging
from datetime import datetime

from config.settings import settings
from backend.app.services.tta_api_sync import _request, _url

logger = logging.getLogger(__name__)

# Phase one ingests closed trips only. Open trips would break the invariant
# that every row in tta_trips is a finished journey — see the design spec §11.
CLOSED = "C"
OPEN = "O"


def fetch_local_trips(from_dt: datetime, to_dt: datetime,
                      status: str = CLOSED) -> list[dict]:
    """POST the local trip report for one window -> list of trip records."""
    fmt = settings.TMS_LOCAL_TRIP_DATE_FORMAT
    payload = {
        "fromDate": from_dt.strftime(fmt),
        "toDate": to_dt.strftime(fmt),
        "tripStatus": status,
    }
    data = _request("POST", _url(settings.TMS_LOCAL_TRIP_ENDPOINT),
                    kind="trips_local", json=payload)
    return data if isinstance(data, list) else []
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add config/settings.py .env.deploy.example backend/app/services/tta_api_sync.py backend/app/services/tta_local_sync.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: local trip feed settings, fetch call and separate watermark"
```

---

## Task 8: Local GPS window resolution

**Files:**
- Modify: `backend/app/services/tta_local_sync.py`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `parse_dt`, `parse_duration_min`, `clean` from `tta_ingestion`; `_fetch_gps_resilient` from `tta_api_sync`.
- Produces: `local_gps_window(trip) -> tuple[datetime | None, datetime | None]`; `_build_local_block_safe(trip) -> tuple[dict, int | None]`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
class TestLocalGpsWindow:
    """Window is dt_booking -> ata_time. NEVER delivery_date, which is
    date-only and reads midnight of the delivery day."""

    def test_arrived_trip_uses_ata(self):
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window({
            "dt_booking": "28-Aug-2026 11:48:50",
            "dt_trip_start": "28-Aug-2026 15:30:23",
            "ata_time": "28-Aug-2026 15:41:05",
            "delivery_date": "28-Aug-2026 00:00:00",
            "transit_time": "  10 Minutes 42 Seconds",
        })
        assert start == datetime(2026, 8, 28, 11, 48, 50)
        assert end == datetime(2026, 8, 28, 15, 41, 5)

    def test_delivery_date_is_never_the_end(self):
        """Regression: delivery_date precedes booking here. Using it would
        yield a negative window and silently fetch nothing."""
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window({
            "dt_booking": "28-Aug-2026 11:48:50",
            "ata_time": "28-Aug-2026 15:41:05",
            "delivery_date": "28-Aug-2026 00:00:00",
        })
        assert end != datetime(2026, 8, 28, 0, 0, 0)

    def test_no_ata_falls_back_to_start_plus_transit(self):
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window({
            "dt_booking": "28-Aug-2026 18:37:00",
            "dt_trip_start": "28-Aug-2026 18:37:00",
            "ata_time": "NA",
            "transit_time": " 4 Hours 24 Minutes 34 Seconds",
        })
        assert start == datetime(2026, 8, 28, 18, 37, 0)
        assert end == datetime(2026, 8, 28, 23, 1, 0)   # +264 min, seconds truncated

    def test_no_ata_and_no_transit_yields_no_window(self):
        """46 of the 255 non-arrived trips have neither. They ingest as trip
        rows with an empty trail — eta_time is a PLAN and must not be used:
        'TRIP CLOSED BY NEXT UPLOAD' means another trip already started on that
        vehicle, so a planned end would pull the next trip's pings into this."""
        from backend.app.services.tta_local_sync import local_gps_window
        assert local_gps_window({
            "dt_booking": "28-Aug-2026 21:32:35",
            "dt_trip_start": "28-Aug-2026 21:32:35",
            "ata_time": "NA", "transit_time": "   ",
            "eta_time": "28-Aug-2026 21:32:35",
        }) == (None, None)

    def test_zero_length_window_is_rejected(self):
        from backend.app.services.tta_local_sync import local_gps_window
        assert local_gps_window({
            "dt_booking": "28-Aug-2026 18:37:00",
            "ata_time": "28-Aug-2026 18:37:00",
        }) == (None, None)

    def test_missing_booking_yields_no_window(self):
        from backend.app.services.tta_local_sync import local_gps_window
        assert local_gps_window({"ata_time": "28-Aug-2026 15:41:05"}) == (None, None)


class TestBuildLocalBlock:

    def test_no_window_is_not_a_failure(self):
        """Matches the zonal contract: an unresolvable window ingests the trip
        with an empty trail rather than holding the watermark forever."""
        from backend.app.services import tta_local_sync as ls
        block, failed = ls._build_local_block_safe(
            {"trip_no": 1, "vehicle_no": "V1", "ata_time": "NA", "transit_time": "   "})
        assert block["gps"] == []
        assert failed is None

    def test_gps_error_is_reported_as_a_failure(self):
        from backend.app.services import tta_local_sync as ls
        with patch.object(ls, "_fetch_gps_resilient", side_effect=RuntimeError("boom")):
            block, failed = ls._build_local_block_safe({
                "trip_no": 42, "vehicle_no": "V1",
                "dt_booking": "28-Aug-2026 11:48:50",
                "ata_time": "28-Aug-2026 15:41:05"})
        assert block["gps"] == []
        assert failed == 42
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestLocalGpsWindow -q`
Expected: FAIL with `ImportError: cannot import name 'local_gps_window'`

- [ ] **Step 3: Write minimal implementation**

Extend the imports at the top of `backend/app/services/tta_local_sync.py`:

```python
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from backend.app.services.tta_api_sync import _fetch_gps_resilient, _request, _url
from backend.app.services.tta_ingestion import clean, parse_dt, parse_duration_min
```

Append:

```python
def local_gps_window(trip: dict):
    """(start, end) for one local trip's ping trail, or (None, None).

    start = dt_booking
    end   = ata_time                        -- the real arrival (274/529)
            or dt_trip_start + transit_time -- administratively closed (209 of 255)

    delivery_date is deliberately absent: it is date-only, sitting at exactly
    00:00:00 on 318/529 rows, so it reads midnight of the delivery day rather
    than the arrival and would truncate every trail.

    eta_time is deliberately absent too. It is a PLAN, and 130 of the
    non-arrived trips closed with 'TRIP CLOSED BY NEXT UPLOAD' — another trip
    had already started on that vehicle, so extending to a planned end would
    attribute the next trip's pings to this one. No trail beats a wrong trail.
    """
    start = parse_dt(trip.get("dt_booking")) or parse_dt(trip.get("booking_date"))
    end = parse_dt(trip.get("ata_time")) or parse_dt(trip.get("ata"))
    if end is None:
        dep = parse_dt(trip.get("dt_trip_start")) or parse_dt(trip.get("dept_date"))
        mins = parse_duration_min(trip.get("transit_time"))
        # `mins` of 0 (a sub-minute transit) would give a zero-width window, so
        # a falsy value correctly resolves to "no window" rather than "now".
        if dep is not None and mins:
            end = dep + timedelta(minutes=mins)
    if start is None or end is None or end <= start:
        return None, None
    return start, end


def _build_local_block_safe(trip: dict):
    """Assemble one {vehicle, trip, gps} block for a local trip.

    Mirrors tta_api_sync._build_block_safe: an unresolvable window is NOT a
    failure (the trip still ingests, with no pings), while a GPS fetch that
    fails every retry is — the caller holds the watermark so the window is
    retried rather than losing the trail.
    """
    vehicle = clean(trip.get("vehicle_no"))
    trip_no = trip.get("trip_no")
    frm, to = local_gps_window(trip)
    if not (vehicle and frm and to):
        return {"vehicle": vehicle, "trip": trip, "gps": []}, None
    try:
        return {"vehicle": vehicle, "trip": trip,
                "gps": _fetch_gps_resilient(vehicle, frm, to)}, None
    except Exception as e:  # noqa: BLE001 — network/HTTP errors are retriable
        logger.error("Local GPS fetch permanently failed for trip %s (%s): %s",
                     trip_no, vehicle, e)
        return {"vehicle": vehicle, "trip": trip, "gps": []}, trip_no
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_local_sync.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: resolve local GPS windows from booking to ata_time"
```

---

## Task 9: Local sync orchestration

**Files:**
- Modify: `backend/app/services/tta_local_sync.py`
- Modify: `backend/app/services/tta_api_sync.py` — `_RUNS_DDL` and `_bootstrap_runs`
- Test: `backend/app/tests/test_local_trip_etl.py`

**Interfaces:**
- Consumes: `fetch_local_trips`, `_build_local_block_safe` (Tasks 7-8); `normalize_local_trip` (Task 5); `ingest_blocks` (Task 6); `_record_run`, `LOCAL_WATERMARK_KEY`, `get_watermark`, `set_watermark` from `tta_api_sync`; `derive_fence_metrics` from `geofence`.
- Produces: `iter_local_block_batches(since, until, status=CLOSED, batch_size=None)` generator yielding `(blocks, failed)`; `run_local_sync(conn=None, trigger="scheduled") -> dict`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_local_trip_etl.py`:

```python
class TestLocalBatching:
    """529 trips/day with one GPS request each. The zonal path's unbounded
    fetch_blocks materialised 22,723,069 ping dicts on 2026-08-26 and exhausted
    the box; the local job must never take that shape."""

    def test_yields_bounded_batches(self):
        from backend.app.services import tta_local_sync as ls

        trips = [{"trip_no": n, "vehicle_no": f"V{n}"} for n in range(250)]
        with patch.object(ls, "fetch_local_trips", return_value=trips), \
             patch.object(ls, "_build_local_block_safe",
                          side_effect=lambda t: ({"vehicle": "V", "trip": t,
                                                  "gps": []}, None)):
            sizes = [len(b) for b, _ in ls.iter_local_block_batches(
                datetime(2026, 8, 28), datetime(2026, 8, 29), batch_size=100)]

        assert sizes == [100, 100, 50]

    def test_failures_are_reported_per_batch(self):
        from backend.app.services import tta_local_sync as ls

        trips = [{"trip_no": n, "vehicle_no": f"V{n}"} for n in range(3)]
        with patch.object(ls, "fetch_local_trips", return_value=trips), \
             patch.object(ls, "_build_local_block_safe",
                          side_effect=lambda t: (
                              {"vehicle": "V", "trip": t, "gps": []},
                              t.get("trip_no") if t.get("trip_no") == 1 else None)):
            failed = [f for _, f in ls.iter_local_block_batches(
                datetime(2026, 8, 28), datetime(2026, 8, 29), batch_size=10)]

        assert failed == [[1]]

    def test_trips_without_a_trip_no_are_dropped(self):
        from backend.app.services import tta_local_sync as ls
        with patch.object(ls, "fetch_local_trips",
                          return_value=[{"vehicle_no": "V1"}, {"trip_no": 7}]), \
             patch.object(ls, "_build_local_block_safe",
                          side_effect=lambda t: ({"vehicle": "V", "trip": t,
                                                  "gps": []}, None)):
            blocks = [b for b, _ in ls.iter_local_block_batches(
                datetime(2026, 8, 28), datetime(2026, 8, 29))]
        assert sum(len(b) for b in blocks) == 1

    def test_records_are_normalised_before_batching(self):
        """The adapter must run inside the generator, or map_trip_row would
        receive raw local keys and produce a mostly-NULL row."""
        from backend.app.services import tta_local_sync as ls
        seen = []
        with patch.object(ls, "fetch_local_trips", return_value=[LOCAL_ROW]), \
             patch.object(ls, "_build_local_block_safe",
                          side_effect=lambda t: (seen.append(t) or
                                                 ({"vehicle": "V", "trip": t,
                                                   "gps": []}, None))):
            list(ls.iter_local_block_batches(datetime(2026, 8, 28),
                                             datetime(2026, 8, 29)))
        assert seen[0]["s_trip_scope"] == "LOCAL"
        assert seen[0]["destination"] == "CRM BARA"


class TestRunLocalSync:

    def _patches(self, ls, failed):
        """Common patch set: one batch, one trip, `failed` as its failure list."""
        return [
            patch.object(ls, "iter_local_block_batches",
                         return_value=iter([([{"vehicle": "V",
                                               "trip": {"trip_no": 1},
                                               "gps": []}], failed)])),
            patch.object(ls, "ingest_blocks",
                         return_value={"trips_upserted": 1, "gps_inserted": 0,
                                       "gps_skipped": 0, "scope_conflicts": 0,
                                       "errors": []}),
            patch.object(ls, "get_watermark", return_value=None),
            patch.object(ls, "_record_run"),
            patch.object(ls, "derive_fence_metrics",
                         return_value={"processed": 0, "by_status": {}}),
            patch.object(ls, "get_connection"),
        ]

    def test_watermark_held_when_gps_failed(self):
        """Same contract as the zonal sync: a GPS failure anywhere means the
        window was not fully captured, so it must be retried."""
        from backend.app.services import tta_local_sync as ls
        from contextlib import ExitStack

        with ExitStack() as stack:
            for p in self._patches(ls, [1]):
                stack.enter_context(p)
            sw = stack.enter_context(patch.object(ls, "set_watermark"))
            result = ls.run_local_sync(trigger="test")

        sw.assert_not_called()
        assert result["status"] == "partial"

    def test_watermark_advances_on_clean_run(self):
        from backend.app.services import tta_local_sync as ls
        from contextlib import ExitStack

        with ExitStack() as stack:
            for p in self._patches(ls, []):
                stack.enter_context(p)
            sw = stack.enter_context(patch.object(ls, "set_watermark"))
            result = ls.run_local_sync(trigger="test")

        sw.assert_called_once()
        assert sw.call_args[1]["key"] == ls.LOCAL_WATERMARK_KEY
        assert result["status"] == "ok"

    def test_records_run_with_local_scope(self):
        from backend.app.services import tta_local_sync as ls

        with patch.object(ls, "iter_local_block_batches", return_value=iter([])), \
             patch.object(ls, "ingest_blocks"), \
             patch.object(ls, "set_watermark"), \
             patch.object(ls, "get_watermark", return_value=None), \
             patch.object(ls, "_record_run") as rec, \
             patch.object(ls, "get_connection"):
            ls.run_local_sync(trigger="test")

        assert rec.call_args[0][1]["s_trip_scope"] == "LOCAL"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_local_trip_etl.py::TestLocalBatching -q`
Expected: FAIL with `AttributeError: module … has no attribute 'iter_local_block_batches'`

- [ ] **Step 3a: Add the scope column to the runs table**

In `backend/app/services/tta_api_sync.py`, add to `_RUNS_DDL` before the `INDEX` line:

```sql
    s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL',
```

and in `_bootstrap_runs`, alongside the existing tolerated ALTER:

```python
        # Added when the local feed arrived; tables created before it default
        # to ZONAL, which is correct for every row that already existed.
        try:
            cur.execute("ALTER TABLE tta_sync_runs "
                        "ADD COLUMN s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL'")
        except Exception:
            pass  # column already present
```

`_record_run` builds its INSERT from the passed dict, so the caller supplying `s_trip_scope` is enough.

- [ ] **Step 3b: Add batching and orchestration**

Extend the imports in `backend/app/services/tta_local_sync.py`:

```python
import threading

from backend.app.core.database import get_connection
from backend.app.services.etl_log import log_event
from backend.app.services.geofence import derive_fence_metrics
from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY, _record_run,
                                               get_watermark, set_watermark)
from backend.app.services.tta_ingestion import ingest_blocks
from backend.app.services.tta_local_adapter import normalize_local_trip
```

Append:

```python
_local_lock = threading.Lock()


def iter_local_block_batches(since, until, status: str = CLOSED,
                             batch_size: int | None = None):
    """Yield (blocks, failed) in bounded batches.

    Deliberately a generator with no whole-window variant. The zonal module
    keeps fetch_blocks() for callers that need everything at once; at ~529
    trips a day this feed must never accumulate a window in memory.
    """
    size = batch_size or max(1, settings.TMS_GPS_BATCH_SIZE)
    raw = fetch_local_trips(since, until, status)
    trips = [normalize_local_trip(t, status, settings.TMS_LOCAL_CNR_ID)
             for t in raw if t.get("trip_no") is not None]
    logger.info("Local trips: %d fetched, %d usable [%s .. %s status=%s]",
                len(raw), len(trips), since, until, status)

    workers = max(1, settings.TMS_GPS_WORKERS)
    for i in range(0, len(trips), size):
        chunk = trips[i:i + size]
        if workers == 1 or len(chunk) <= 1:
            results = [_build_local_block_safe(t) for t in chunk]
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_build_local_block_safe, chunk))
        yield [b for b, _ in results], [f for _, f in results if f is not None]


def run_local_sync(conn=None, trigger: str = "scheduled") -> dict:
    """One local sync cycle. Returns 'already_running' if one is in flight."""
    if not _local_lock.acquire(blocking=False):
        logger.info("Local sync already running — skipping %s trigger", trigger)
        return {"status": "already_running"}

    own_conn = conn is None
    started = datetime.now()
    totals = {"blocks": 0, "trips": 0, "gps_inserted": 0, "gps_skipped": 0,
              "scope_conflicts": 0}
    failures, errors = [], []
    try:
        if own_conn:
            conn = get_connection()

        window_end = datetime.now()
        lookback = timedelta(minutes=settings.TMS_LOCAL_SYNC_LOOKBACK_MINUTES)
        watermark = get_watermark(conn, key=LOCAL_WATERMARK_KEY)
        window_start = (watermark or window_end) - lookback

        log_event("run", status="started", detail=f"{trigger}/local",
                  window_start=window_start.isoformat(),
                  window_end=window_end.isoformat())

        # Ingest each batch and let it go — peak memory stays bounded by
        # (batch_size x pings-per-trip) however wide the window is.
        for blocks, failed in iter_local_block_batches(window_start, window_end):
            failures.extend(failed)
            if not blocks:
                continue
            summary = ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
            totals["blocks"] += len(blocks)
            totals["trips"] += summary.get("trips_upserted", 0)
            totals["gps_inserted"] += summary.get("gps_inserted", 0)
            totals["gps_skipped"] += summary.get("gps_skipped", 0)
            totals["scope_conflicts"] += summary.get("scope_conflicts", 0)
            errors.extend(summary.get("errors", []))

            # Derived on the batch that just landed, for the same reason as the
            # zonal path: GPS is purged after GPS_RETENTION_DAYS, so this is the
            # only moment the pings are guaranteed to exist.
            trip_nos = [b["trip"].get("trip_no") for b in blocks
                        if b["trip"].get("trip_no") is not None]
            if trip_nos:
                try:
                    derive_fence_metrics(conn, trip_nos)
                except Exception as e:  # noqa: BLE001
                    logger.exception("Local geofence derivation failed for a batch")
                    errors.append(f"geofence derivation: {e}")

        # Advance ONLY on a fully captured window, exactly as the zonal sync
        # does — a held watermark re-pulls, and dedup absorbs the overlap.
        if failures:
            logger.warning("Holding local watermark: %d trip(s) had GPS failures: %s",
                           len(failures), failures[:20])
        else:
            set_watermark(conn, window_end, key=LOCAL_WATERMARK_KEY)

        finished = datetime.now()
        status = "partial" if failures else "ok"
        _record_run(conn, {
            "trigger_type": trigger, "status": status, "s_trip_scope": "LOCAL",
            "window_start": window_start, "window_end": window_end,
            "blocks_fetched": totals["blocks"], "trips_upserted": totals["trips"],
            "gps_inserted": totals["gps_inserted"],
            "gps_skipped": totals["gps_skipped"],
            "gps_failed": len(failures), "legacy_trips_synced": 0,
            "error": "; ".join(errors[:5]) or None,
            "started_at": started, "finished_at": finished,
            "elapsed_seconds": round((finished - started).total_seconds(), 1),
        })
        log_event("run", status=status, detail=f"{trigger}/local", **totals)
        return {
            "status": status, "trigger": trigger, "scope": "LOCAL",
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "blocks_fetched": totals["blocks"],
            "trips_upserted": totals["trips"],
            "gps_inserted": totals["gps_inserted"],
            "gps_skipped": totals["gps_skipped"],
            "gps_failed": len(failures),
            "scope_conflicts": totals["scope_conflicts"],
            "errors": errors[:50],
        }

    except Exception as e:  # noqa: BLE001
        logger.exception("Local sync failed")
        finished = datetime.now()
        try:
            _record_run(conn, {
                "trigger_type": trigger, "status": "error", "s_trip_scope": "LOCAL",
                "error": str(e), "started_at": started, "finished_at": finished,
                "elapsed_seconds": round((finished - started).total_seconds(), 1),
            })
        except Exception:
            pass
        return {"status": "error", "scope": "LOCAL", "error": str(e)}
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        _local_lock.release()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_local_sync.py backend/app/services/tta_api_sync.py backend/app/tests/test_local_trip_etl.py
git commit -m "feat: local sync orchestration with its own watermark and batching"
```

---

## Task 10: Backend filter plumbing

Two edits carry the feature; the rest make it visible. Steps 3a and 3b alone light up all 13 `/tta/dashboard/*` routes, every TTA-source drill-down and all 4 `/transporters/*` routes, because they share one dependency and one cached frame.

**Files:**
- Modify: `backend/app/services/tta_dashboard.py` — `_LOAD_SQL`, `apply_filters`, `GROUP_FIELDS`, `meta`, `RECORD_COLS`
- Modify: `backend/app/api/tta_dashboard.py:21-63`
- Modify: `backend/app/services/drilldown_catalog.py:85-101`
- Modify: `docs/CHARTS.md`, `docs/DATABASE_SCHEMA.md`, `docs/CONSIGNOR_SCOPED_API_FILTERS.md`
- Test: `backend/app/tests/test_trip_scope.py`

**Interfaces:**
- Consumes: `s_trip_scope` column (Task 3).
- Produces: frame column `trip_scope`; filter param `trip_scopes` (`||`-joined); `meta()["trip_scopes"]`.

- [ ] **Step 1: Write the failing test**

Append to `backend/app/tests/test_trip_scope.py`:

```python
class TestScopeFilter:

    def test_frame_exposes_trip_scope(self, conn):
        from backend.app.services import tta_dashboard as tta
        tta._CACHE["df"] = None
        df = tta.load_df(conn)
        assert "trip_scope" in df.columns
        assert set(df["trip_scope"].dropna().unique()) <= {"ZONAL", "LOCAL"}

    def test_filter_selects_one_scope(self, conn):
        from backend.app.services import tta_dashboard as tta
        tta._CACHE["df"] = None
        df = tta.load_df(conn)
        got = tta.apply_filters(df, {"trip_scopes": ["ZONAL"]})
        assert len(got) == int((df["trip_scope"] == "ZONAL").sum())
        assert set(got["trip_scope"].unique()) <= {"ZONAL"}

    def test_scopes_partition_the_frame(self, conn):
        """Every trip is in exactly one bucket — no row may be lost between."""
        from backend.app.services import tta_dashboard as tta
        tta._CACHE["df"] = None
        df = tta.load_df(conn)
        z = len(tta.apply_filters(df, {"trip_scopes": ["ZONAL"]}))
        l = len(tta.apply_filters(df, {"trip_scopes": ["LOCAL"]}))
        assert z + l == len(df)

    def test_meta_advertises_scope_options(self, conn):
        from backend.app.services import tta_dashboard as tta
        tta._CACHE["df"] = None
        assert "trip_scopes" in tta.meta(conn)

    def test_endpoint_accepts_the_param(self, db_available):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from backend.app.api import tta_dashboard as api

        app = FastAPI()
        app.include_router(api.router)
        r = TestClient(app).get("/tta/dashboard/kpis", params={"trip_scopes": "ZONAL"})
        assert r.status_code == 200

    def test_catalog_advertises_the_filter(self):
        from backend.app.services import drilldown_catalog as cat
        assert "trip_scopes" in cat.TTA_FILTERS
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest backend/app/tests/test_trip_scope.py::TestScopeFilter -q`
Expected: FAIL — `trip_scope` not in frame columns

- [ ] **Step 3a: Select the column**

In `backend/app/services/tta_dashboard.py`, add to `_LOAD_SQL` after the `t.c_trip_status` line:

```sql
       t.s_trip_scope              AS trip_scope,
```

The column is `NOT NULL`, so no derivation is needed in `load_df` — it arrives as `'ZONAL'` or `'LOCAL'` already.

- [ ] **Step 3b: Add the filter**

In `apply_filters`, change the last entry of the `(param, column)` list from

```python
                       ("trip_status", "trip_status")]:
```

to

```python
                       ("trip_status", "trip_status"),
                       # Which upstream feed the trip came from: ZONAL | LOCAL.
                       ("trip_scopes", "trip_scope")]:
```

In `backend/app/api/tta_dashboard.py`, add the parameter after `trip_status`:

```python
    trip_scopes: str = "",      # upstream feed: ZONAL | LOCAL (t.s_trip_scope)
```

and the dict entry after `"trip_status"`:

```python
        "trip_scopes": multi(trip_scopes),
```

- [ ] **Step 3c: Make it groupable, visible and advertised**

In `tta_dashboard.py`, extend `GROUP_FIELDS`:

```python
GROUP_FIELDS = ["transporter", "destination", "vehicle_category", "own_market",
                "consignor", "consignee", "ship_to_site", "device_type", "origin",
                "trip_scope"]
```

In `meta()`, add to the empty-frame dict:

```python
                "own_market": [], "trip_scopes": []}
```

and to the populated return, after `own_market`:

```python
        "trip_scopes": sorted(df["trip_scope"].dropna().unique().tolist()),
```

Add to `RECORD_COLS`, after `"trip_closed_reason"`:

```python
    "trip_scope",
```

In `backend/app/services/drilldown_catalog.py`, extend `TTA_FILTERS`:

```python
    "device_types", "asset_makes", "delivery_status", "trip_status", "trip_scopes",
```

and `DRILL_GROUP_FIELDS`:

```python
    "consignee", "ship_to_site", "device_type", "origin", "vehicle_no",
    "driver_name", "trip_scope",
```

- [ ] **Step 3d: Update the docs**

In `docs/CHARTS.md`, amend the filter-bar description at line 9 to read:

```
Date + Transporter + Destination + Vehicle + Own/Market + Consignor + Zonal/Local
```

and add beneath it:

```
Zonal vs Local is the upstream feed a trip came from, stamped at ingest.
The two scopes have materially different valid-trip rates — local trips
record an arrival on ~52% of closed trips against zonal's ~76% — so any
chart comparing them must show the denominator per scope, not just the rate.
```

In `docs/DATABASE_SCHEMA.md`, add the six new `tta_trips` columns and `tta_trip_metrics.s_ship_to_address` to Diagram B and the table catalog.

In `docs/CONSIGNOR_SCOPED_API_FILTERS.md`, add `trip_scopes` to the filter vocabulary table with values `ZONAL` / `LOCAL`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest backend/app/tests/ -q`
Expected: all PASS — including the existing `test_drilldown.py` suite, which pins that every KPI has a matching drill

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tta_dashboard.py backend/app/api/tta_dashboard.py backend/app/services/drilldown_catalog.py backend/app/tests/test_trip_scope.py docs/CHARTS.md docs/DATABASE_SCHEMA.md docs/CONSIGNOR_SCOPED_API_FILTERS.md
git commit -m "feat: trip_scopes filter across the TTA analytics stack"
```

---

## Task 11: Frontend filter control

**Files:**
- Modify: `frontend/src/services/ttaDashboard.ts:4-43`
- Modify: `frontend/src/components/tta/dashboard/FilterBar.tsx`

**Interfaces:**
- Consumes: the `trip_scopes` query param and `meta.trip_scopes` (Task 10).
- Produces: `TTAFilters.tripScopes: string[]`.

`FilterContext.tsx` is fully generic over `TTAFilters` and needs no change.

- [ ] **Step 1: Extend the filter shape**

In `frontend/src/services/ttaDashboard.ts`:

```ts
/** Shared global filters for every TTA analytics page. */
export interface TTAFilters {
  dateFrom: string;
  dateTo: string;
  transporters: string[];
  destinations: string[];
  vehicleCategories: string[];
  ownMarket: string[];
  consignors: string[];
  /** Upstream feed the trip came from: 'ZONAL' | 'LOCAL'. */
  tripScopes: string[];
}

export const EMPTY_FILTERS: TTAFilters = {
  dateFrom: '', dateTo: '', transporters: [], destinations: [],
  vehicleCategories: [], ownMarket: [], consignors: [], tripScopes: [],
};
```

In `filtersToParams`, before `return p;`:

```ts
  if (f.tripScopes.length) p.trip_scopes = f.tripScopes.join('||');
```

In `DashboardMeta`, alongside `own_market`:

```ts
  trip_scopes: string[];
```

- [ ] **Step 2: Add the control**

In `frontend/src/components/tta/dashboard/FilterBar.tsx`, include it in the active count:

```tsx
  const active =
    filters.transporters.length + filters.destinations.length +
    filters.vehicleCategories.length + filters.ownMarket.length +
    filters.consignors.length + filters.tripScopes.length +
    (filters.dateFrom ? 1 : 0) + (filters.dateTo ? 1 : 0);
```

and add the control after the Consignor `MultiSelect`:

```tsx
        <MultiSelect label="Zonal/Local" options={meta?.trip_scopes ?? []}
          selected={filters.tripScopes}
          onChange={v => setFilters({ ...filters, tripScopes: v })} />
```

- [ ] **Step 3: Typecheck and build**

Run: `cd frontend && npm run build`
Expected: builds with no TypeScript errors. A `TTAFilters` object literal anywhere else in the codebase that now lacks `tripScopes` surfaces here — fix each by adding `tripScopes: []`.

- [ ] **Step 4: Verify in the running app**

Start the app, open `/analytics`, and confirm:
- a "Zonal/Local" dropdown appears in the filter bar with both options
- selecting `LOCAL` changes the trip count in the bar's right-hand summary
- the KPI tiles and at least one chart change with it
- Reset clears it

- [ ] **Step 5: Commit**

```bash
git add frontend/src/services/ttaDashboard.ts frontend/src/components/tta/dashboard/FilterBar.tsx
git commit -m "feat: zonal/local filter control in the analytics filter bar"
```

---

## Task 12: Supervised first backfill, then enable the schedule

Not a code-first task — this is the operational gate before the local sync is allowed to run unattended. The feed is ~529 closed trips/day with one GPS request each, and the zonal path's unbounded equivalent exhausted the machine on 2026-08-26.

- [ ] **Step 1: Run one narrow window by hand**

```bash
python -c "
import sys; sys.path.insert(0,'.')
from datetime import datetime
from backend.app.core.database import get_connection
from backend.app.services.tta_local_sync import iter_local_block_batches
from backend.app.services.tta_ingestion import ingest_blocks
conn = get_connection()
for blocks, failed in iter_local_block_batches(datetime(2026,8,28), datetime(2026,8,29)):
    s = ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
    print(len(blocks), 'blocks;', s['trips_upserted'], 'trips;',
          s['gps_inserted'], 'pings;', len(failed), 'gps failures')
conn.close()
"
```

- [ ] **Step 2: Check what landed**

```bash
python -c "
import sys; sys.path.insert(0,'.')
from backend.app.core.database import get_connection
conn = get_connection()
with conn.cursor() as cur:
    cur.execute('SELECT s_trip_scope, COUNT(*) n, SUM(dt_trip_ata IS NOT NULL) arrived, SUM(i_gps_ping_count > 0) with_gps FROM tta_trips GROUP BY 1')
    for r in cur.fetchall(): print(r)
    cur.execute(\"SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope='LOCAL' AND s_dest_node_name LIKE '%(%'\")
    print('destinations with an unstripped code (must be 0):', cur.fetchone())
    cur.execute(\"SELECT COUNT(*) n FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no=t.i_trip_no WHERE t.s_trip_scope='LOCAL' AND m.s_transit_time IS NOT NULL AND m.i_transit_time_min IS NULL\")
    print('unparsed local durations (must be 0):', cur.fetchone())
conn.close()
"
```

Expected: ~529 `LOCAL` rows, roughly 52% arrived, and **zero** on both of the last two checks. A non-zero unstripped-code count means the Task 5 splitter is not being applied; a non-zero unparsed-duration count means the Task 1 parser is not reaching the metrics mapper.

- [ ] **Step 3: Re-run the same window and confirm idempotency**

The sync deliberately re-fetches a lookback overlap on every run, so the dedup
paths carry real weight. Re-run the Step 1 command verbatim, then:

```bash
python -c "
import sys; sys.path.insert(0,'.')
from backend.app.core.database import get_connection
conn = get_connection()
with conn.cursor() as cur:
    cur.execute(\"SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope='LOCAL'\")
    print('local trips after re-run (must be unchanged):', cur.fetchone())
    cur.execute('SELECT COUNT(*) n FROM (SELECT i_trip_no, s_device_id, dt_message FROM tta_trip_gps GROUP BY 1,2,3 HAVING COUNT(*) > 1) d')
    print('duplicate ping keys (must be 0):', cur.fetchone())
    cur.execute(\"SELECT COUNT(DISTINCT CONCAT(s_org_node_name,'|',s_dest_node_name)) n FROM tta_trips WHERE s_dest_node_name IN (SELECT s_dest_node_name FROM tta_trips WHERE s_trip_scope='LOCAL')\")
    print('lanes over shared destinations:', cur.fetchone())
conn.close()
"
```

Expected: the trip count is identical to Step 2 (the upsert absorbed the
re-fetch), and **zero** duplicate ping keys. The last query is a sanity read —
a local destination must group onto the same lane as the zonal rows for that
destination, not a parallel one; if the count doubled against Step 2 the code
splitter is not being applied.

Note the pre-existing caveat in `uq_gps_ping`: it includes `s_device_id`, which
`map_gps_row` allows to be NULL, and MySQL treats NULLs as distinct in a unique
key. Local trips all carry a device id (529/529 observed), so this should not
bite here — but a non-zero duplicate count with NULL device ids is that known
issue, not a regression from this work.

- [ ] **Step 4: Confirm the purge guard is not backing up**

```bash
python -m backend.app.services.db_maintenance purge --dry-run
```

Expected: `trips_blocked_from_purge` has not jumped. Local trips flow through `derive_fence_metrics` like zonal ones, so they should acquire `tta_trip_fence_metrics` rows and become purgeable. A climbing number means derivation is failing for local trips and their pings will accumulate.

- [ ] **Step 5: Enable the schedule**

Only once steps 1-4 are clean, set `TMS_LOCAL_SYNC_ENABLED=1` and register `run_local_sync` on the scheduler alongside the zonal job in `backend/app/core/scheduler.py`, following the existing `_job` / `apply_config` pattern with `max_instances=1, coalesce=True`:

```python
def _local_job():
    from backend.app.services.tta_local_sync import run_local_sync
    run_local_sync(trigger="scheduled")
```

registered in `apply_config` under its own job id, gated on `settings.TMS_LOCAL_SYNC_ENABLED` and using `settings.TMS_LOCAL_SYNC_INTERVAL_MINUTES`.

- [ ] **Step 6: Commit**

```bash
git add backend/app/core/scheduler.py
git commit -m "feat: schedule the local trip sync"
```
