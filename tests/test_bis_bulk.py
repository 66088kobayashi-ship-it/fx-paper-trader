import io
import zipfile

import pandas as pd
import pytest

from fxpaper import carry as CY


def bulk(last: str) -> bytes:
    rows = ["FREQ,Frequency,REF_AREA,Reference area,2026-12-01," + last]
    rows += [f"D,Daily,{a},x,1.0,2.0" for a in CY.BIS_AREA.values()]
    rows += ["M,Monthly,US,x,9,9"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("WS_CBPOL_csv_col.csv", "\n".join(rows))
    return buf.getvalue()


def test_bulk_matches_api_layout():
    w = CY._parse_bis_bulk(bulk("2026-12-21"), "2003-01-01", pd.Timestamp("2027-01-02"))
    assert list(w.columns) == CY.CCYS
    assert list(w.index) == ["2026-12-01", "2026-12-21"]
    assert w.loc["2026-12-21", "USD"] == pytest.approx(0.02)


def test_bulk_rejects_stale_file():
    with pytest.raises(RuntimeError, match="stale"):
        CY._parse_bis_bulk(bulk("2026-12-21"), "2003-01-01", pd.Timestamp("2027-02-01"))
