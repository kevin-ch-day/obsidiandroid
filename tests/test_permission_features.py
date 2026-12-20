"""Tests for permission feature extraction fault-handling behavior."""

from __future__ import annotations

import pandas as pd
import pytest

from obsidiandroid.orchestration import permission_features


def test_literal_feature_does_not_shadow_aggregate(monkeypatch):
    rows = pd.DataFrame({
        "sample_id": [1, 1], "permission_string": ["total-count", "example.P"],
        "permission_source": ["UNKNOWN"] * 2, "protection_level": ["UNKNOWN"] * 2,
    })
    monkeypatch.setattr(permission_features, "_fetch_permission_rows", lambda _: rows)
    result = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}), min_permission_support=1
    )
    assert result["perm__total_count"].tolist() == [2]
    assert result["perm__token__total_count"].tolist() == [1]


@pytest.fixture(autouse=True)
def _permit_baseline_legacy_feature_tests(monkeypatch):
    """Existing legacy feature tests exercise features, not the V2 gate."""

    monkeypatch.setattr(
        permission_features, "assert_legacy_observation_read_allowed", lambda: None
    )


def test_grouped_permission_counts_preserve_per_observation_pattern_counts() -> None:
    permissions = pd.DataFrame(
        {
            "sample_id": [1, 1, 1, 2, 2, 99],
            "permission_string": [
                "android.permission.SEND_SMS",
                "android.permission.READ_SMS",
                "android.permission.INTERNET",
                "android.permission.CAMERA",
                "com.vendor.permission.SPECIAL",
                "android.permission.SEND_SMS",
            ],
        }
    )
    features = pd.DataFrame({"sample_id": [1, 2, 3], "signal": [1, 2, 3]})

    result = permission_features.augment_grouped_permission_counts(permissions, features)

    by_id = result.set_index("sample_id")
    assert by_id.loc[1, "perm_grp__sms_telephony_count"] == 2
    assert by_id.loc[1, "perm_grp__network_c2_count"] == 1
    assert by_id.loc[2, "perm_grp__surveillance_sensor_count"] == 1
    assert by_id.loc[2, "perm_grp__oem_vendor_specific_count"] == 1
    assert by_id.loc[3, "perm_grp__sms_telephony_count"] == 0


def test_permission_fetch_sets_degraded_flag_on_db_error(monkeypatch) -> None:
    """Dev/smoke profiles: DB fetch failures set the degraded flag and return a baseline frame."""
    monkeypatch.setattr(permission_features.app_config, "RUNTIME_EVIDENCE_MODE", False, raising=False)
    monkeypatch.setattr(permission_features.app_config, "RUNTIME_IS_DEV_PROFILE", True, raising=False)
    monkeypatch.setattr(
        permission_features.app_config,
        "PERMISSION_ENRICHMENT_STRICT_IN_EVIDENCE",
        False,
        raising=False,
    )

    def _raise(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(permission_features.db_engine, "execute_permission_query", _raise)
    samples_df = pd.DataFrame({"sample_id": [1, 2]})
    out = permission_features.build_permission_feature_frame(samples_df)

    assert list(out.columns) == ["sample_id"]
    assert bool(permission_features.app_config.RUNTIME_PERMISSION_ENRICHMENT_DEGRADED) is True


def test_permission_fetch_strict_evidence_raises_integrity(monkeypatch) -> None:
    """Strict evidence mode should hard-fail when permission enrichment query fails."""
    monkeypatch.setattr(permission_features.app_config, "RUNTIME_EVIDENCE_MODE", True, raising=False)
    monkeypatch.setattr(
        permission_features.app_config,
        "PERMISSION_ENRICHMENT_STRICT_IN_EVIDENCE",
        True,
        raising=False,
    )

    def _raise(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(permission_features.db_engine, "execute_permission_query", _raise)
    samples_df = pd.DataFrame({"sample_id": [1]})
    with pytest.raises(RuntimeError) as exc:
        permission_features.build_permission_feature_frame(samples_df)
    assert "[INTEGRITY]" in str(exc.value)


def test_permission_features_prefer_permission_string_norm_when_available(monkeypatch) -> None:
    permission_features.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        permission_features.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string", "permission_string_norm"],
    )
    captured: dict[str, object] = {}

    def _fake_execute_permission_query(query, **kwargs):
        captured["query"] = query
        captured["kwargs"] = kwargs
        return pd.DataFrame(
            {
                "sample_id": [1, 1],
                "permission_string_raw": [
                    "android.permission.READ_SMS",
                    "ANDROID.PERMISSION.read_sms",
                ],
                "permission_string": [
                    "android.permission.read_sms",
                    "android.permission.read_sms",
                ],
                "permission_source": ["AOSP", "AOSP"],
                "protection_level": ["DANGEROUS", "DANGEROUS"],
            }
        )

    monkeypatch.setattr(
        permission_features.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}),
        min_permission_support=1,
    )

    query = str(captured.get("query", ""))
    assert "permission_string_norm" in query
    assert "BINARY o.permission_string = BINARY ops.permission_string" in query
    assert "AND o.vendor_id IS NOT NULL" in query
    assert "ops.vendor_id = o.vendor_id" not in query
    assert "OR o.vendor_id IS NULL" not in query
    assert bool(captured["kwargs"]["as_dataframe"]) is True
    assert "perm__android_permission_read_sms" in out.columns
    assert int(out.loc[out["sample_id"] == 1, "perm__android_permission_read_sms"].iloc[0]) == 1


def test_permission_features_fall_back_when_permission_string_norm_is_unavailable(monkeypatch) -> None:
    permission_features.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        permission_features.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string"],
    )
    captured: dict[str, object] = {}

    def _fake_execute_permission_query(query, **kwargs):
        captured["query"] = query
        captured["kwargs"] = kwargs
        return pd.DataFrame(
            {
                "sample_id": [1, 1],
                "permission_string_raw": [
                    "android.permission.READ_SMS",
                    "ANDROID.PERMISSION.read_sms",
                ],
                "permission_string": [
                    "android.permission.read_sms",
                    "android.permission.read_sms",
                ],
                "permission_source": ["AOSP", "AOSP"],
                "protection_level": ["DANGEROUS", "DANGEROUS"],
            }
        )

    monkeypatch.setattr(
        permission_features.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}),
        min_permission_support=1,
    )

    query = str(captured.get("query", ""))
    assert "ops.permission_string_norm" not in query
    assert "LOWER(TRIM(ops.permission_string)) AS permission_string" in query
    assert "BINARY o.permission_string = BINARY ops.permission_string" in query
    assert "AND o.vendor_id IS NOT NULL" in query
    assert "LOWER(TRIM(o.permission_string))" not in query
    assert "OR o.vendor_id IS NULL" not in query
    assert bool(captured["kwargs"]["as_dataframe"]) is True
    assert "perm__android_permission_read_sms" in out.columns
    assert int(out.loc[out["sample_id"] == 1, "perm__android_permission_read_sms"].iloc[0]) == 1


def test_app_defined_is_not_counted_as_oem(monkeypatch) -> None:
    monkeypatch.setattr(
        permission_features,
        "_fetch_permission_rows",
        lambda _sample_ids: pd.DataFrame(
            {
                "sample_id": [1, 1],
                "permission_string": ["com.example.permission.ONE", "com.vendor.permission.TWO"],
                "permission_source": ["APP_DEFINED", "OEM"],
                "protection_level": ["UNKNOWN", "SIGNATURE"],
            }
        ),
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}), min_permission_support=1
    )
    assert int(out.loc[0, "perm__oem_count"]) == 1


def test_permission_bag_merges_sanitized_name_collisions(monkeypatch) -> None:
    monkeypatch.setattr(
        permission_features,
        "_fetch_permission_rows",
        lambda _sample_ids: pd.DataFrame(
            {
                "sample_id": [1, 2, 2],
                "permission_string": [
                    "android.permission.billing",
                    "android.permission..billing",
                    "android.permission.billing",
                ],
                "permission_source": ["AOSP", "UNKNOWN", "AOSP"],
                "protection_level": ["NORMAL", "UNKNOWN", "NORMAL"],
            }
        ),
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1, 2]}), min_permission_support=1
    )
    name = "perm__android_permission_billing"
    assert list(out.columns).count(name) == 1
    assert out.set_index("sample_id")[name].to_dict() == {1: 1, 2: 1}
    assert out.set_index("sample_id")["perm__total_count"].to_dict() == {1: 1, 2: 2}


def _oem_fanout_rows(protection_levels: list[str]) -> pd.DataFrame:
    """Rows as the feature query returns them when one OEM token matches several dictionary rows."""
    count = len(protection_levels)
    return pd.DataFrame(
        {
            "sample_id": [1] * count,
            "permission_string_raw": ["com.vendor.permission.TWO"] * count,
            "permission_string": ["com.vendor.permission.two"] * count,
            "permission_source": ["OEM"] * count,
            "protection_level": protection_levels,
        }
    )


def test_oem_dictionary_fanout_counts_one_observation_once(monkeypatch) -> None:
    monkeypatch.setattr(
        permission_features,
        "_fetch_permission_rows",
        lambda _sample_ids: _oem_fanout_rows(["SIGNATURE", "SIGNATURE"]),
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}), min_permission_support=1
    )
    row = out.set_index("sample_id").loc[1]
    assert int(row["perm__total_count"]) == 1
    assert int(row["perm__oem_count"]) == 1


def test_conflicting_oem_dictionary_fanout_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(
        permission_features,
        "_fetch_permission_rows",
        lambda _sample_ids: _oem_fanout_rows(["DANGEROUS", "NORMAL"]),
    )
    with pytest.raises(ValueError, match="multiple rows for one observation"):
        permission_features.build_permission_feature_frame(
            pd.DataFrame({"sample_id": [1]}), min_permission_support=1
        )


def test_case_variant_observations_are_not_collapsed(monkeypatch) -> None:
    monkeypatch.setattr(
        permission_features,
        "_fetch_permission_rows",
        lambda _sample_ids: pd.DataFrame(
            {
                "sample_id": [1, 1],
                "permission_string_raw": [
                    "com.google.android.c2dm.permission.RECEIVE",
                    "com.google.android.c2dm.permission.receive",
                ],
                "permission_string": ["com.google.android.c2dm.permission.receive"] * 2,
                "permission_source": ["GOOGLE", "GOOGLE"],
                "protection_level": ["SIGNATURE", "UNKNOWN"],
            }
        ),
    )
    out = permission_features.build_permission_feature_frame(
        pd.DataFrame({"sample_id": [1]}), min_permission_support=1
    )
    assert int(out.set_index("sample_id").loc[1, "perm__total_count"]) == 2


def test_permission_fetch_failure_stops_research_profiles(monkeypatch) -> None:
    """Non-dev profiles must not train on silently empty permission features."""
    monkeypatch.setattr(permission_features.app_config, "RUNTIME_EVIDENCE_MODE", False, raising=False)
    monkeypatch.setattr(permission_features.app_config, "RUNTIME_IS_DEV_PROFILE", False, raising=False)
    monkeypatch.setattr(
        permission_features.app_config, "PERMISSION_ENRICHMENT_STRICT_IN_EVIDENCE", False, raising=False
    )

    def _raise(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(permission_features.db_engine, "execute_permission_query", _raise)
    with pytest.raises(RuntimeError, match="Permission enrichment DB fetch failed"):
        permission_features.build_permission_feature_frame(pd.DataFrame({"sample_id": [1, 2]}))
    assert bool(permission_features.app_config.RUNTIME_PERMISSION_ENRICHMENT_DEGRADED) is True
