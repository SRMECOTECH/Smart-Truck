# Comparing Smart Truck with eTrans

How to check that Smart Truck's trip totals match eTrans for a given day, and
why the two can briefly differ.

## How eTrans counts a day

- eTrans selects trips by **departure date**.
- It returns only **closed** trips. A trip appears in eTrans the moment it
  closes, which is often days after it departed (zonal: half within 57 hours,
  some up to 11 days).
- It returns **one record per delivery**. A zonal trip with three drops comes
  back as three records with the same trip number.

So the count for a past departure day keeps rising for up to about 11 days, as
the trips that left that day close.

Smart Truck uses the same rules: departure date, closed trips only, every
delivery stored. It picks up newly closed trips on every scheduled run (zonal
and local about once an hour) and checks the last 30 days against eTrans
every night.

## Compare like with like

| eTrans | Smart Truck (Dashboard, Trips page) |
|---|---|
| Number of records | **Deliveries** |
| Number of distinct trip numbers | **Total Trips** |

Comparing eTrans records with Total Trips will always show a gap on zonal,
because multi-drop trips count once in Total Trips. Example, zonal departures
on 18 Oct 2026: 183 records, 166 trips.

Pick the same feed (Zonal or Local) and the same departure date range on both
sides.

## Procedure

1. **Admin (from the office network):** open **ETL Monitor**, find the
   departure day under *Daily check against eTrans* and press **Re-check**
   for each feed. This asks eTrans for that day right now and loads anything
   not yet stored. Wait until the row shows **match**, *Missing 0*, and a
   *Checked* time of a minute or two ago. Days not yet in the table can be
   covered with *Check last 30 days now*.
2. **Auditor:** within a few minutes of that check, pull the same day from
   eTrans and compare it with Smart Truck using the table above. The numbers
   should be equal.

The ETL Monitor is only reachable from the admin network, so step 1 is done by
the Smart Truck admin, not the audit team.

## If the numbers still differ

- **eTrans is higher by a few:** trips closed after the check. Re-check and
  compare again. The row's *Missing* column lists the trip numbers (hover it).
- **Smart Truck is higher:** the *Extra* column lists deliveries that are
  stored but no longer returned by eTrans, for example a trip eTrans reopened.
  Report these to the admin.
- **The row shows mismatch or error after a re-check:** the record could not be
  stored. *Missing records* on the same screen gives the reason. Raise it with
  the admin; this is a real problem and not a timing gap.

For a field-by-field comparison an admin can also run:

    python scripts/compare_etrans.py --scope ZONAL --from 2026-10-18 --to 2026-10-18
