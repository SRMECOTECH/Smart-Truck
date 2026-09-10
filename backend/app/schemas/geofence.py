"""Request/response shapes for the geofence API.

Coordinates in THIS module are always (latitude, longitude), matching the WKT
the database stores. GeoJSON payloads are the exception and are handled inside
geofence_import, which swaps them -- RFC 7946 positions are [lng, lat] and that
is not a convention we get to choose.
"""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

Role = Literal["origin", "destination", "both"]


class FenceIn(BaseModel):
    """Author one fence. Supply either `ring` or `centre_lat`/`centre_long`/`radius_m`."""

    node_name: str = Field(..., description="must match tta_trips.s_org_node_name / s_dest_node_name")
    role: Role = "destination"
    cnr_id: int = Field(0, description="0 = shared across consignors")
    node_no: Optional[int] = None
    notes: Optional[str] = None

    ring: Optional[list[tuple[float, float]]] = Field(
        None, description="polygon boundary as [[lat, lng], ...]; closed automatically")
    centre_lat: Optional[float] = None
    centre_long: Optional[float] = None
    radius_m: Optional[int] = Field(None, gt=0, description="stored as a buffered polygon")

    @model_validator(mode="after")
    def _one_geometry(self):
        has_ring = bool(self.ring)
        has_circle = (self.centre_lat is not None and self.centre_long is not None
                      and self.radius_m is not None)
        if has_ring == has_circle:
            raise ValueError(
                "supply exactly one of: `ring`, or `centre_lat` + `centre_long` + `radius_m`")
        if has_ring and len(self.ring) < 3:
            raise ValueError("a polygon ring needs at least 3 points")
        return self


class ImportIn(BaseModel):
    """Bulk import. `geojson` is a FeatureCollection; `rows` is a parsed CSV."""

    geojson: Optional[dict[str, Any]] = None
    rows: Optional[list[dict[str, Any]]] = None
    cnr_id: int = 0
    default_role: Role = "destination"

    @model_validator(mode="after")
    def _one_payload(self):
        if bool(self.geojson) == bool(self.rows):
            raise ValueError("supply exactly one of `geojson` or `rows`")
        return self


class DeriveIn(BaseModel):
    """Fill gaps from gps_facility_anchors. Never overwrites an authored fence."""

    cnr_id: int = 0
    # min_length so an empty list is a 422 at the edge rather than an `IN ()`
    # syntax error surfacing as a bare 500 from deep inside the service.
    roles: list[Role] = Field(default=["origin", "destination"], min_length=1)
