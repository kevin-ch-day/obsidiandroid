"""Permission trend dates preserve VirusTotal provenance across catalog availability."""

import pandas as pd
import pytest

from obsidiandroid.pipeline.permission_trends import sample_permission_data


@pytest.mark.parametrize("catalog_available", [False, True])
def test_permission_trends_fall_back_only_to_vt_dates(monkeypatch, catalog_available):
    catalog_dates = pd.DataFrame(
        {
            "sample_id": [3, 4],
            "vt_first_seen_itw_date": ["2022-01-01", "2019-02-01"],
            "vt_first_submission_at_utc": ["2022-04-01", "2020-04-01"],
        }
    )
    monkeypatch.setattr(
        sample_permission_data,
        "fetch_temporal_fields_for_samples",
        lambda sample_ids: catalog_dates if catalog_available else catalog_dates.iloc[:0],
    )
    samples = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5],
            "vt_first_seen_itw_date": ["2024-01-01", None, None, "2018-01-01", None],
            "vt_first_submission_at_utc": ["2024-03-01", "2023-02-01", None, None, None],
            "effective_first_seen_at_utc": [None, None, None, "2021-03-01", None],
            "source_dates": [None, None, None, None, '[{"type":"source_first_seen","value":"2019-01-01"}]'],
        }
    )

    result = sample_permission_data.attach_temporal_catalog_fields(samples)

    assert result["effective_first_seen_month"].fillna("").tolist() == [
        "2024-01", "2023-02", "2022-01" if catalog_available else "", "2021-03", "",
    ]
    assert result.loc[3, "vt_first_seen_itw_date"] == pd.Timestamp("2018-01-01", tz="UTC")
    assert pd.isna(result.loc[4, "vt_first_submission_at_utc"])
    assert result.loc[4, "source_dates"] == samples.loc[4, "source_dates"]


@pytest.mark.parametrize("sample_ids", [[], [1]])
def test_permission_trends_accepts_missing_vt_date_columns(monkeypatch, sample_ids):
    monkeypatch.setattr(sample_permission_data, "fetch_temporal_fields_for_samples", lambda _: pd.DataFrame())
    samples = pd.DataFrame({"sample_id": sample_ids})

    result = sample_permission_data.attach_temporal_catalog_fields(samples)

    assert len(result) == len(sample_ids)
    assert result["effective_first_seen_at_utc"].isna().all()
    assert result["effective_first_seen_year"].isna().all()
