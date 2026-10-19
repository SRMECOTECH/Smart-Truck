"""Generic SQL fragment builders.

Small, stateless helpers that return `(clause, params)` pairs for splicing into
a WHERE list. They know nothing about consignors, dates-as-a-domain, or any
particular table — `consignor.py` supplies the tenant-scoped fragments and
these assemble and complement them:

    where, params = and_where(base_clause(scope, "cnr_id"),
                              *date_frags("trip_start", date_from, date_to))
"""


def date_frags(col: str, date_from: str, date_to: str) -> list[tuple[str, list]]:
    """Restrict a DATETIME `col` to the day range [date_from, date_to].

    `date_to` names a *day*, not an instant: it is expanded to end-of-day
    (`< date_to + 1 day`) so a plain YYYY-MM-DD includes that whole day.
    Comparing a DATETIME with `<= 'YYYY-MM-DD'` instead resolves to midnight
    and silently drops the final day — every endpoint must use this helper so
    a trip list and a KPI over the same window always count the same trips.

    Empty strings drop the bound. Output feeds straight into `and_where`.
    """
    frags: list[tuple[str, list]] = []
    if date_from:
        frags.append((f"{col} >= %s", [date_from]))
    if date_to:
        frags.append((f"{col} < DATE_ADD(%s, INTERVAL 1 DAY)", [date_to]))
    return frags


def and_where(*fragments: tuple[str, list]) -> tuple[str, list]:
    """Combine (clause, params) fragments into a single 'WHERE a AND b' string.

    Empty clauses are dropped. Returns ('', []) when nothing applies.
    """
    clauses, params = [], []
    for clause, p in fragments:
        if clause:
            clauses.append(clause)
            params.extend(p)
    if not clauses:
        return "", []
    return "WHERE " + " AND ".join(clauses), params


# Every KPI describes exactly one feed: ZONAL (long-haul, the default) or LOCAL
# (in-plant). There is deliberately no "both feeds" choice — the two feeds have
# different journeys, fields and denominators, so a blended number describes
# neither. `trips` and tta_trips hold both feeds tagged by scope; every reader
# filters through trips_from() / trip_scope_param().
TRIP_SCOPES = ("ZONAL", "LOCAL")
TRIP_SCOPE_NOTE = ("trip_scope: ZONAL (default, long-haul) or LOCAL (in-plant feed); one "
                   "feed at a time. Local trips carry no distance or delivery status.")


def resolve_trip_scope(trip_scope: str = "", trip_scopes: str = "") -> str:
    """The single feed a request asks for. Accepts trip_scope=ZONAL|LOCAL or the
    analytics list param trip_scopes with exactly one value; empty = ZONAL.
    Anything else (ALL, both feeds, unknown) is a 400."""
    from fastapi import HTTPException
    asked = {x.strip().upper() for x in (trip_scopes or "").split("||") if x.strip()}
    if trip_scope and trip_scope.strip():
        asked.add(trip_scope.strip().upper())
    if not asked:
        return "ZONAL"
    if len(asked) > 1 or not asked <= set(TRIP_SCOPES):
        raise HTTPException(400, "trip_scope must be exactly one of ZONAL, LOCAL "
                                 "(one feed at a time; there is no 'all feeds' option)")
    return asked.pop()


def trip_scope_param(trip_scope: str = "ZONAL") -> str:
    """FastAPI dependency: validated, upper-cased trip_scope (ZONAL by default)."""
    return resolve_trip_scope(trip_scope)


def trips_from(trip_scope: str = "ZONAL") -> str:
    """The `trips` source for a scope, used in place of the bare table name:
    ``FROM {trips_from(scope)} t``. A literal (scope is whitelisted), so it adds
    no %s placeholders and cannot shift any query's parameter order."""
    v = (trip_scope or "ZONAL").upper()
    if v not in TRIP_SCOPES:
        raise ValueError(f"bad trip_scope {trip_scope!r}")
    return f"(SELECT * FROM trips WHERE trip_scope = '{v}')"


# One row per DELIVERY for the tta_* SQL boards (Trips page + its drills).
#
# eTrans sends one record per delivery; KPIs are counted per delivery
# (decided 2026-10-18). Join this after `FROM tta_trips t`: it exposes the
# delivery's own values under the alias `m`, with the same column names
# tta_trip_metrics uses, so existing fragments such as
# "m.i_delivery_delta_min > 0" read the delivery, not the trip's last drop.
# A blank on a delivery is a real blank and is never filled from the trip row,
# which holds the LAST drop; only a trip with no legs at all uses the trip row.
TTA_DELIVERY_JOIN = """
JOIN (
    SELECT tt.i_trip_no,
           COALESCE(l.i_trip_seq, 1)                                  AS i_trip_seq,
           IF(l.i_trip_no IS NULL, tt.dt_trip_start, l.dt_trip_start)                AS dt_trip_start,
           IF(l.i_trip_no IS NULL, tt.s_dest_node_name, l.s_dest_node_name)          AS s_dest_node_name,
           IF(l.i_trip_no IS NULL, tt.s_cne_name, l.s_cne_name)                      AS s_cne_name,
           IF(l.i_trip_no IS NULL, mm.s_delivery_status, l.s_delivery_status)        AS s_delivery_status,
           IF(l.i_trip_no IS NULL, tt.dt_trip_eta, l.dt_trip_eta)                    AS dt_trip_eta,
           IF(l.i_trip_no IS NULL, tt.dt_trip_end, l.dt_trip_end)                    AS dt_trip_end,
           IF(l.i_trip_no IS NULL, tt.dt_trip_ata, l.dt_trip_ata)     AS dt_trip_ata,
           IF(l.i_trip_no IS NULL, mm.dt_ata_out, l.dt_ata_out)       AS dt_ata_out,
           IF(l.i_trip_no IS NULL, mm.i_delivery_delta_min, l.i_delivery_delta_min) AS i_delivery_delta_min,
           IF(l.i_trip_no IS NULL, mm.i_transit_time_min, l.i_transit_time_min)     AS i_transit_time_min,
           IF(l.i_trip_no IS NULL, mm.i_detention_min, l.i_detention_min)           AS i_detention_min,
           IF(l.i_trip_no IS NULL, mm.i_moving_time_min, l.i_moving_time_min)       AS i_moving_time_min,
           IF(l.i_trip_no IS NULL, mm.i_stoppage_time_min, l.i_stoppage_time_min)   AS i_stoppage_time_min,
           IF(l.i_trip_no IS NULL, mm.i_speed_violation, l.i_speed_violation)       AS i_speed_violation,
           IF(l.i_trip_no IS NULL, mm.d_distance_travelled_km, l.d_distance_travelled_km) AS d_distance_travelled_km
    FROM tta_trips tt
    LEFT JOIN tta_trip_metrics mm ON mm.i_trip_no = tt.i_trip_no
    LEFT JOIN tta_trip_legs l ON l.i_trip_no = tt.i_trip_no
) m ON m.i_trip_no = t.i_trip_no
"""


# The delivery's own provider fields for a legacy `trips` row (one row per
# delivery: trip_no + trip_seq). Exposes alias `m` with s_delivery_status, the
# column the old tta_trip_metrics join was read through — that join gave every
# drop the trip's LAST drop's status. The trip row is used only for a trip
# with no stored legs at all.
LEGACY_DELIVERY_JOIN = """
LEFT JOIN (
    SELECT tt.i_trip_no, COALESCE(l.i_trip_seq, 1) AS i_trip_seq,
           IF(l.i_trip_no IS NULL, mm.s_delivery_status, l.s_delivery_status) AS s_delivery_status
    FROM tta_trips tt
    LEFT JOIN tta_trip_metrics mm ON mm.i_trip_no = tt.i_trip_no
    LEFT JOIN tta_trip_legs l ON l.i_trip_no = tt.i_trip_no
) m ON m.i_trip_no = t.trip_no AND m.i_trip_seq = COALESCE(t.trip_seq, 1)
"""
