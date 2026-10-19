"""GPS compliance = trips with uptime >= target / trips that report uptime."""
import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import gps_compliance


def test_share_of_trips_at_or_above_target_ignoring_missing():
    s = pd.Series([100, 95, 90, 89.9, np.nan, None])
    assert gps_compliance(s) == 75.0            # 3 of the 4 trips with a reading are >= 90
    assert gps_compliance(s, 95) == 50.0


def test_no_reading_is_null_not_zero():
    assert gps_compliance(pd.Series([np.nan, None], dtype=float)) is None
