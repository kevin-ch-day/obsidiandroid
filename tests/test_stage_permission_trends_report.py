from contextlib import closing
import json
from pathlib import Path
import sqlite3
import numpy as np
import pandas as pd
import pytest

from obsidiandroid.pipeline import stage_permission_trends_report as report_stage
from obsidiandroid.pipeline.permission_trends import attack_mapping as perm_attack_mapping
from obsidiandroid.pipeline.permission_trends import bundle_exports as perm_bundle_exports
from obsidiandroid.pipeline.permission_trends import bundle_manifest as perm_bundle_manifest
from obsidiandroid.pipeline.permission_trends import bundle_metadata as perm_bundle_metadata
from obsidiandroid.pipeline.permission_trends import pattern_framework as perm_pattern_framework
from obsidiandroid.pipeline.permission_trends import sample_permission_data as sample_perm_data
from obsidiandroid.pipeline.permission_trends import reporting_support as perm_trends_reporting_support
from obsidiandroid.pipeline.permission_trends import publish_paths as permission_publish_paths
from obsidiandroid.pipeline.permission_trends import signal_assignments, signal_prevalence
from obsidiandroid.pipeline.permission_trends import stats, stats_core


def test_compute_consensus_metrics_produces_expected_columns():
    votes_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 1, 2, 2],
            "vendor": ["a", "b", "c", "a", "b"],
            "parsed_family": ["x", "x", "y", "z", "z"],
        }
    )
    result = report_stage._compute_consensus_metrics(votes_df=votes_df, prefix="all")

    assert not result.empty
    assert "consensus_score_all_vendors" in result.columns
    assert "consensus_entropy_all_vendors" in result.columns
    row1 = result[result["sample_id"] == 1].iloc[0]
    assert row1["vendor_count_all"] == 3
    assert row1["top1_vote_share_all"] == 0.666667


def test_build_type_confusion_summary_counts_within_and_cross_type_errors():
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 20, 30, 40],
            "type_slug": ["banker", "banker", "dropper", "rat"],
        }
    )
    model_results = {
        "true_labels": {"1": "10", "2": "20", "3": "30"},
        "prediction_metadata": {
            "1": {"decoded_label": "20", "confidence": 0.9},  # banker->banker
            "2": {"decoded_label": "30", "confidence": 0.8},  # banker->dropper
            "3": {"decoded_label": "30", "confidence": 0.95},  # correct
        },
    }
    summary_df, detail_df = report_stage._build_type_confusion_summary(
        sample_core_df=sample_core_df,
        model_results=model_results,
        run_id="test_run",
    )

    assert not summary_df.empty
    summary = dict(zip(summary_df["error_type"], summary_df["count"]))
    assert summary["within_type_error"] == 1
    assert summary["cross_type_error"] == 1
    assert summary["total_error"] == 2
    assert len(detail_df) == 2


def test_filter_permission_rows_by_view_uses_dictionary_matches():
    df = pd.DataFrame(
        {
            "permission_string": [
                "android.permission.read_sms",
                "android.permission.get_installed_apps",
                "com.vendor.app.permission.foo",
            ],
            "permission_source": ["AOSP", "AOSP", "OEM"],
            "is_aosp_dict_match": [1, 0, 0],
            "is_oem_dict_match": [0, 1, 1],
        }
    )

    aosp_only = report_stage._filter_permission_rows_by_view(df, view_name="aosp_only")
    ecosystem = report_stage._filter_permission_rows_by_view(df, view_name="ecosystem")

    assert aosp_only["permission_string"].tolist() == ["android.permission.read_sms"]
    assert set(ecosystem["permission_string"].tolist()) == {
        "android.permission.read_sms",
        "android.permission.get_installed_apps",
        "com.vendor.app.permission.foo",
    }


def test_fetch_permission_rows_for_samples_prefers_permission_string_norm(monkeypatch) -> None:
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string", "permission_string_norm"],
    )
    captured: list[str] = []

    def _fake_execute_permission_query(query, **kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        captured.append(query)
        if "vw_permission_vt_current_governed" in query:
            return pd.DataFrame(
                {
                    "permission_string": ["android.permission.read_sms"],
                    "effective_source_family_key": ["aosp_public_manifest"],
                    "candidate_source_family_key": [""],
                    "effective_review_lane": ["public_aosp_candidate_review"],
                    "effective_resolution_semantics": ["exact_concept"],
                }
            )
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
                "protection_level": ["DANGEROUS", "DANGEROUS"],
                "permission_source": ["AOSP", "AOSP"],
                "is_aosp_dict_match": [1, 1],
                "is_oem_dict_match": [0, 0],
            }
        )

    monkeypatch.setattr(
        sample_perm_data.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )

    out = sample_perm_data.fetch_permission_rows_for_samples([1])
    assert "permission_string_norm" in captured[0]
    assert out["permission_string"].tolist() == ["android.permission.read_sms"]
    assert out["effective_resolution_semantics"].tolist() == ["exact_concept"]
    assert "WHERE LOWER(observed_token) IN" in captured[1]


def test_fetch_permission_rows_for_samples_falls_back_without_norm(monkeypatch) -> None:
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string"],
    )
    captured: dict[str, object] = {}

    def _fake_execute_permission_query(query, **kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        captured.setdefault("queries", []).append(query)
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
                "protection_level": ["DANGEROUS", "DANGEROUS"],
                "permission_source": ["AOSP", "AOSP"],
                "is_aosp_dict_match": [1, 1],
                "is_oem_dict_match": [0, 0],
            }
        )

    monkeypatch.setattr(
        sample_perm_data.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )

    out = sample_perm_data.fetch_permission_rows_for_samples([1])
    assert "LOWER(TRIM(ops.permission_string))" in captured["queries"][0]
    assert "ops.permission_string_norm" not in captured["queries"][0]
    assert out["permission_string"].tolist() == ["android.permission.read_sms"]


def test_fetch_permission_rows_governs_raw_token_before_display_alias(monkeypatch) -> None:
    """Governance must use the observed token, not the later reporting alias."""
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string", "permission_string_norm"],
    )
    observed_governance_params: list[object] = []

    def _fake_execute_permission_query(query, *, params=(), **_kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        if "vw_permission_vt_current_governed" in query:
            observed_governance_params.extend(params)
            return pd.DataFrame(
                {
                    "permission_string": ["android.permission.system_overlay_window"],
                    "effective_source_family_key": ["aosp_public_manifest"],
                    "candidate_source_family_key": [""],
                    "effective_review_lane": ["public_aosp_candidate_review"],
                    "effective_resolution_semantics": ["exact_concept"],
                }
            )
        return pd.DataFrame(
            {
                "sample_id": [1],
                "permission_string_raw": ["android.permission.SYSTEM_OVERLAY_WINDOW"],
                "permission_string": ["android.permission.system_overlay_window"],
                "protection_level": ["DANGEROUS"],
                "permission_source": ["AOSP"],
                "is_aosp_dict_match": [1],
                "is_oem_dict_match": [0],
            }
        )

    monkeypatch.setattr(sample_perm_data.db_engine, "execute_permission_query", _fake_execute_permission_query)

    out = sample_perm_data.fetch_permission_rows_for_samples([1])

    assert observed_governance_params == ["android.permission.system_overlay_window"]
    assert out["permission_string"].tolist() == ["android.permission.system_alert_window"]
    assert out["effective_resolution_semantics"].tolist() == ["exact_concept"]


def test_fetch_permission_rows_reports_start_and_completion_for_each_batch(monkeypatch) -> None:
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string", "permission_string_norm"],
    )

    def _fake_execute_permission_query(_query, *, params, **_kwargs):
        if "android_permission_research_gate_v2_candidate" in _query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        return pd.DataFrame(
            {
                "sample_id": list(params),
                "permission_string_raw": ["android.permission.READ_SMS"] * len(params),
                "permission_string": ["android.permission.read_sms"] * len(params),
                "protection_level": ["DANGEROUS"] * len(params),
                "permission_source": ["AOSP"] * len(params),
                "is_aosp_dict_match": [1] * len(params),
                "is_oem_dict_match": [0] * len(params),
            }
        )

    monkeypatch.setattr(
        sample_perm_data.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )
    events: list[dict[str, object]] = []

    out = sample_perm_data.fetch_permission_rows_for_samples(
        list(range(1, 502)),
        progress_callback=events.append,
    )

    assert len(out) == 501
    batch_events = [event for event in events if event["phase"] in {"start", "complete"}]
    assert [(event["phase"], event["batch_number"]) for event in batch_events] == [
        ("start", 1),
        ("complete", 1),
        ("start", 2),
        ("complete", 2),
    ]
    assert batch_events[-1]["total_batches"] == 2
    assert batch_events[-1]["returned_row_count"] == 1
    assert batch_events[-1]["cumulative_rows"] == 501
    assert [event["phase"] for event in events[-2:]] == ["governance_start", "governance_complete"]


def test_fetch_permission_rows_uses_indexed_dictionary_keys_when_available(monkeypatch) -> None:
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()

    def _table_columns(table: str) -> list[str]:
        return {
            "android_permission_obs_sample": ["sample_id", "permission_string", "permission_string_norm"],
            "android_permission_dict_aosp": ["constant_value", "constant_value_norm"],
            "android_permission_dict_oem": ["permission_string", "permission_string_norm"],
        }[table]

    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        _table_columns,
    )
    captured: list[str] = []

    def _fake_execute_permission_query(query, **_kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        captured.append(query)
        if "vw_permission_vt_current_governed" in query:
            return pd.DataFrame(
                {
                    "permission_string": ["android.permission.read_sms"],
                    "effective_source_family_key": ["aosp_public_manifest"],
                    "candidate_source_family_key": [""],
                    "effective_review_lane": ["public_aosp_candidate_review"],
                    "effective_resolution_semantics": ["exact_concept"],
                }
            )
        return pd.DataFrame(
            {
                "sample_id": [1],
                "permission_string_raw": ["android.permission.READ_SMS"],
                "permission_string": ["android.permission.read_sms"],
                "protection_level": ["DANGEROUS"],
                "permission_source": ["AOSP"],
                "is_aosp_dict_match": [1],
                "is_oem_dict_match": [0],
            }
        )

    monkeypatch.setattr(
        sample_perm_data.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )

    sample_perm_data.fetch_permission_rows_for_samples([1])

    assert "BINARY a.constant_value = BINARY ops.permission_string" in captured[0]
    assert "a.lifecycle_status = 'invalid_token'" in captured[0]
    assert "= a.constant_value_norm" not in captured[0]
    assert "BINARY o.permission_string = BINARY ops.permission_string" in captured[0]
    assert "AND o.vendor_id IS NOT NULL" in captured[0]
    assert "= o.permission_string_norm" not in captured[0]
    assert "ops.vendor_id = o.vendor_id" not in captured[0]
    assert "OR o.vendor_id IS NULL" not in captured[0]
    assert "LOWER(TRIM(a.constant_value))" not in captured[0]
    assert "LEFT JOIN vw_permission_vt_current_governed" not in captured[0]
    assert "FROM vw_permission_vt_current_governed" in captured[1]
    assert "WHERE LOWER(observed_token) IN" in captured[1]


def test_js_distance_zero_for_identical() -> None:
    p = np.array([0.2, 0.3, 0.5], dtype=float)
    assert stats_core.js_distance(p, p) == pytest.approx(0.0, abs=1e-9)


def test_build_family_permission_similarity_annotates_pattern_fields() -> None:
    family_prevalence_df = pd.DataFrame(
        [
            {
                "family_canonical": "fam_a",
                "type_slug": "banker",
                "family_support": 12,
                "permission": "android.permission.read_sms",
                "prevalence_pct": 100.0,
            },
            {
                "family_canonical": "fam_a",
                "type_slug": "banker",
                "family_support": 12,
                "permission": "android.permission.receive_sms",
                "prevalence_pct": 100.0,
            },
            {
                "family_canonical": "fam_b",
                "type_slug": "banker",
                "family_support": 14,
                "permission": "android.permission.read_sms",
                "prevalence_pct": 100.0,
            },
            {
                "family_canonical": "fam_b",
                "type_slug": "banker",
                "family_support": 14,
                "permission": "android.permission.receive_sms",
                "prevalence_pct": 100.0,
            },
        ]
    )

    out = report_stage._build_family_permission_similarity(family_prevalence_df)  # pylint: disable=protected-access

    assert len(out) == 1
    row = out.iloc[0]
    assert row["pattern_basis"] == "RAW_PERMISSION+FAMILY_LEVEL+MIXED"
    assert row["pattern_label"] == "Certain Pattern"
    assert row["pattern_confidence"] == "high"
    assert "shared-pattern similarity" in row["pattern_reason"]


def test_spearman_similarity_preserves_constant_input_as_undefined() -> None:
    details = report_stage._spearman_similarity_details(  # pylint: disable=protected-access
        np.array([0.0, 0.0]), np.array([0.0, 1.0])
    )
    assert details["spearman_correlation"] is None
    assert details["correlation_status"] == "constant_input"
    assert details["left_profile_constant"] is True


def test_annotate_similarity_patterns_marks_conflicting_metrics() -> None:
    df = pd.DataFrame(
        [
            {
                "support_a": 12,
                "support_b": 15,
                "cosine_similarity": 0.82,
                "jaccard_similarity": 0.10,
                "spearman_correlation": 0.90,
                "same_type_flag": False,
            }
        ]
    )

    out = perm_pattern_framework.annotate_similarity_patterns(
        df,
        support_a_col="support_a",
        support_b_col="support_b",
        same_type_col="same_type_flag",
        basis="type_permission_similarity",
    )

    row = out.iloc[0]
    assert row["pattern_label"] == "Very Weak Pattern"
    assert row["pattern_basis"] == "RAW_PERMISSION+TYPE_LEVEL+MIXED"
    assert "similarity metrics disagree" in row["pattern_reason"]


def test_annotate_similarity_patterns_marks_neutral_rank_agreement_as_conflicting() -> None:
    df = pd.DataFrame(
        [
            {
                "support_a": 12,
                "support_b": 15,
                "cosine_similarity": 0.82,
                "jaccard_similarity": 0.82,
                "spearman_correlation": 0.0,
                "same_type_flag": True,
            }
        ]
    )

    out = perm_pattern_framework.annotate_similarity_patterns(
        df,
        support_a_col="support_a",
        support_b_col="support_b",
        same_type_col="same_type_flag",
        basis="family_permission_similarity",
    )

    row = out.iloc[0]
    assert row["pattern_label"] == "Very Weak Pattern"
    assert "similarity metrics disagree" in row["pattern_reason"]


def test_build_banker_temporal_pattern_rows_annotates_latest_quarter_patterns() -> None:
    temporal_trends_df = pd.DataFrame(
        [
            {
                "run_id": "r1",
                "period_quarter": "2025-Q1",
                "year": 2025,
                "quarter": 1,
                "sample_count": 12,
                "banker_sample_count": 5,
                "banker_read_sms_prevalence": 0.80,
                "banker_receive_sms_prevalence": 0.60,
                "banker_send_sms_prevalence": 0.20,
                "banker_bind_accessibility_service_prevalence": 0.40,
                "banker_system_alert_window_prevalence": 0.50,
                "banker_request_install_packages_prevalence": 0.10,
            }
        ]
    )

    out = report_stage._build_banker_temporal_pattern_rows(  # pylint: disable=protected-access
        temporal_trends_df=temporal_trends_df,
        run_id="r1",
    )

    assert not out.empty
    read_sms = out[out["permission"] == "android.permission.read_sms"].iloc[0]
    assert read_sms["pattern_basis"] == "RAW_PERMISSION+TYPE_LEVEL+TEMPORAL"
    assert read_sms["pattern_label"] == "Moderate-Strong Pattern"
    assert int(read_sms["positive_count"]) == 4
    assert "prevalence-only evidence is capped" in read_sms["pattern_reason"]


def test_bh_fdr_monotone() -> None:
    p = [0.01, 0.04, 0.10]
    out = stats_core.bh_fdr(p)
    assert len(out) == 3
    assert all(0.0 <= x <= 1.0 for x in out)


def test_spearman_with_bootstrap_strong_correlation() -> None:
    x = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    y = pd.Series([1.1, 2.0, 3.2, 3.9, 5.1])
    rho, _p, _lo, _hi = stats_core.spearman_with_bootstrap_ci(x, y, bootstrap_resamples=30)
    assert rho > 0.99


def test_spearman_bootstrap_batch_matches_scalar_reference_with_ties() -> None:
    """Batching must preserve deterministic draws and average-tie rank semantics."""
    x = pd.Series([0, 0, 1, 1, 2, 2, 3, 3], dtype=float)
    y = pd.Series([3, 3, 2, 2, 1, 1, 0, 0], dtype=float)
    _rho, _p, actual_low, actual_high = stats_core.spearman_with_bootstrap_ci(
        x,
        y,
        bootstrap_resamples=100,
        rng_seed=123,
    )

    rng = np.random.default_rng(123)
    scalar_boot = []
    for _ in range(100):
        indices = rng.integers(0, len(x), size=len(x))
        corr, _ = stats_core.spearman_stat(x.to_numpy()[indices], y.to_numpy()[indices])
        if not np.isnan(corr):
            scalar_boot.append(corr)

    assert actual_low == pytest.approx(float(np.quantile(scalar_boot, 0.025)), abs=1e-12)
    assert actual_high == pytest.approx(float(np.quantile(scalar_boot, 0.975)), abs=1e-12)


def test_fetch_permission_aggregates_prefers_permission_string_norm(monkeypatch) -> None:
    sample_perm_data.permission_contracts.reset_permission_obs_norm_cache()
    monkeypatch.setattr(
        sample_perm_data.permission_contracts.db_engine,
        "get_table_columns",
        lambda _table: ["sample_id", "permission_string", "permission_string_norm"],
    )
    captured: dict[str, object] = {}

    def _fake_execute_permission_query(query, **kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        captured["query"] = query
        return pd.DataFrame(
            {
                "sample_id": [1],
                "permission_obs_rows": [2],
                "permission_unique_count": [1],
                "permission_common_rows": [0],
            }
        )

    monkeypatch.setattr(
        sample_perm_data.db_engine,
        "execute_permission_query",
        _fake_execute_permission_query,
    )

    out = sample_perm_data.fetch_permission_aggregates()

    assert "permission_string_norm" in str(captured.get("query", ""))
    assert int(out.loc[0, "permission_unique_count"]) == 1


def test_fetch_permission_aggregates_batches_only_cohort_members(monkeypatch) -> None:
    monkeypatch.setattr(sample_perm_data.permission_contracts, "permission_obs_norm_available", lambda: True)
    calls = []

    def fake_query(query, *, params, **kwargs):
        if "android_permission_research_gate_v2_candidate" in query:
            calls.append(("gate", params, 1))
            return pd.DataFrame({"legacy_observation_reads": ["ALLOW"]})
        assert "COUNT(*)" in query
        assert "COUNT(DISTINCT COALESCE(NULLIF(TRIM(permission_string_norm)" in query
        if params is not None:
            assert query.index("WHERE sample_id IN (") < query.index("GROUP BY sample_id")
            assert query.count("%s") == len(params)
        else:
            assert "WHERE sample_id IN (" not in query
        result = pd.read_sql_query(query.replace("%s", "?"), conn, params=params)
        calls.append(("aggregate", params, len(result)))
        return result

    monkeypatch.setattr(sample_perm_data.db_engine, "execute_permission_query", fake_query)
    sample_ids = list(range(100, 601))
    values = (
        ("android.permission.INTERNET", "android.permission.internet"),
        ("android.permission.internet", "android.permission.internet"),
        (" android.permission.CAMERA ", None),
        (None, None),
    )
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE android_permission_obs_sample (sample_id INTEGER, permission_string TEXT, permission_string_norm TEXT)")
        conn.executemany(
            "INSERT INTO android_permission_obs_sample VALUES (?, ?, ?)",
            ((sample_id, raw, norm) for sample_id in range(1, 2_001) for raw, norm in values),
        )
        scoped = sample_perm_data.fetch_permission_aggregates([*sample_ids, 100])
        assert calls == [("gate", (), 1), ("aggregate", tuple(sample_ids[:500]), 500), ("aggregate", (600,), 1)]

        calls.clear()
        all_samples = sample_perm_data.fetch_permission_aggregates()
        assert calls == [("gate", (), 1), ("aggregate", None, 2_000)]
    expected = all_samples[all_samples["sample_id"].isin(sample_ids)].reset_index(drop=True)
    pd.testing.assert_frame_equal(scoped, expected)
    assert scoped.iloc[0].tolist() == [100, 4, 2, 2]

    calls.clear()
    assert sample_perm_data.fetch_permission_aggregates([]).columns.tolist() == list(all_samples.columns)
    assert calls == []


def test_permission_trends_reads_aggregates_and_rows_for_the_same_cohort(monkeypatch, tmp_path) -> None:
    class ReachedPermissionRows(Exception):
        pass

    samples = pd.DataFrame({"sample_id": [3, 2, 1], "sha256": ["b" * 64, "a" * 64, "a" * 64]})
    calls = []

    def capture_aggregates(sample_ids):
        calls.append(("aggregates", sample_ids))
        return pd.DataFrame({
            "sample_id": [1], "permission_obs_rows": [3],
            "permission_unique_count": [2], "permission_common_rows": [1],
        })

    def capture_rows(sample_ids, *, progress_callback):
        calls.append(("rows", sample_ids))
        assert callable(progress_callback)
        raise ReachedPermissionRows

    monkeypatch.setattr(report_stage, "_resolve_permission_bundle_dir", lambda _run_id: tmp_path)
    monkeypatch.setattr(report_stage, "_attach_temporal_catalog_fields", lambda sample_core: sample_core)
    monkeypatch.setattr(report_stage, "_fetch_permission_aggregates", capture_aggregates)
    monkeypatch.setattr(report_stage, "_fetch_permission_rows_for_samples", capture_rows)

    with pytest.raises(ReachedPermissionRows):
        report_stage.run_permission_trends_report_stage(samples, None, None, None, "run", "profile")
    assert calls == [("aggregates", [1, 3]), ("rows", [1, 3])]


def test_build_permission_anomalies_excludes_stale_zero_count_rule():
    df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "sha256": ["a" * 64, "b" * 64, "short", "c" * 64],
            "android_package_name": ["pkg.one", "pkg.two", "pkg.three", ""],
            "android_permission_count": [0, 2, 0, 0],
            "permission_obs_rows": [5, 0, 0, 0],
        }
    )

    out = report_stage._build_permission_anomalies(df, run_id="r1")
    reasons = set(out["reason"].tolist())
    assert "run_id" in out.columns

    assert "catalog_permission_count_zero_but_obs_rows_exist" not in reasons
    assert "catalog_permission_count_nonzero_but_missing_obs_rows" in reasons
    assert "missing_or_invalid_sha256" in reasons
    assert "missing_package_name" in reasons


def test_select_banker_summary_rows_prioritizes_forced_permissions():
    df = pd.DataFrame(
        {
            "permission": [
                "android.permission.bind_accessibility_service",
                "android.permission.system_alert_window",
                "android.permission.read_sms",
                "android.permission.get_installed_apps",
            ],
            "odds_ratio": [50.0, 3.0, 1.0, 900.0],
            "p_value_fdr_bh": [1e-8, 1e-4, 0.6, 1e-40],
            "forced_permission_flag": [1, 1, 1, 0],
        }
    )

    out = report_stage._select_banker_summary_rows(df, limit=3)

    assert len(out) == 3
    assert set(out["permission"].tolist()) == {
        "android.permission.bind_accessibility_service",
        "android.permission.system_alert_window",
        "android.permission.read_sms",
    }


def test_zip_bundle_uses_bundle_name(tmp_path: Path):
    bundle_dir = tmp_path / "paper_bundle_test123"
    artifact_dir = bundle_dir / "permission_trends"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "dummy.txt").write_text("ok", encoding="utf-8")

    zip_path = report_stage._zip_bundle(bundle_dir)

    assert Path(zip_path).name == "paper_bundle_test123.zip"
    assert Path(zip_path).exists()


def test_zip_bundle_for_permission_trends_targets_parent_bundle(tmp_path: Path):
    bundle_root = tmp_path / "paper_bundle_abc"
    bundle_dir = bundle_root / "permission_trends"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "dummy.txt").write_text("ok", encoding="utf-8")

    zip_path = report_stage._zip_bundle(bundle_dir)

    assert Path(zip_path).name == "permission_trends.zip"
    assert Path(zip_path).exists()


def test_zip_bundle_for_permission_trends_module_root_uses_bundle_name(tmp_path: Path):
    bundle_dir = tmp_path / "permission_trends"
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "dummy.txt").write_text("ok", encoding="utf-8")

    zip_path = report_stage._zip_bundle(bundle_dir)

    assert Path(zip_path).name == "permission_trends.zip"
    assert Path(zip_path).exists()


@pytest.mark.parametrize("catalog_has_dates", [False, True])
def test_temporal_enrichment_only_looks_up_missing_fields(monkeypatch, catalog_has_dates):
    core = pd.DataFrame({
        "sample_id": [1, 2, 3, 4],
        "vt_first_seen_itw_date": ["2025-01-01", None, "2023-01-01", None],
        "vt_first_submission_at_utc": ["2025-02-01", "2025-03-01", None, None],
        "effective_first_seen_at_utc": [None, None, "2022-01-01", None],
    })
    lookups = []

    def fetch(ids):
        lookups.append(ids)
        if not catalog_has_dates:
            return pd.DataFrame()
        return pd.DataFrame({
            "sample_id": [2, 3],
            "vt_first_seen_itw_date": ["2024-12-01", "2021-01-01"],
            "vt_first_submission_at_utc": ["2025-04-01", "2023-05-01"],
        })

    monkeypatch.setattr(sample_perm_data, "fetch_temporal_fields_for_samples", fetch)
    enriched = sample_perm_data.attach_temporal_catalog_fields(core).set_index("sample_id")
    assert lookups == [[2, 3, 4]]
    assert enriched.loc[1, "effective_first_seen_month"] == "2025-01"
    assert enriched.loc[2, "effective_first_seen_month"] == ("2024-12" if catalog_has_dates else "2025-03")
    assert enriched.loc[2, "vt_first_submission_at_utc"] == pd.Timestamp("2025-03-01", tz="UTC")
    assert enriched.loc[3, "vt_first_seen_itw_date"] == pd.Timestamp("2023-01-01", tz="UTC")
    assert enriched.loc[3, "effective_first_seen_month"] == "2022-01"
    assert pd.isna(enriched.loc[4, "effective_first_seen_at_utc"])


def test_sample_level_permission_metrics_inclusive_counts_unknown():
    sample_core_df = pd.DataFrame({"sample_id": [1, 2]})
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 1, 2],
            "permission_string": ["a", "b", "c", "d"],
            "protection_level": pd.Series(["DANGEROUS", "UNKNOWN", pd.NA, "NORMAL"], dtype="string"),
        }
    )

    out = report_stage._build_sample_level_permission_metrics(sample_core_df, permission_rows_df)
    row1 = out[out["sample_id"] == 1].iloc[0]
    row2 = out[out["sample_id"] == 2].iloc[0]

    assert int(row1["dangerous_count_strict"]) == 1
    assert int(row1["dangerous_count_inclusive"]) == 3
    assert int(row2["dangerous_count_strict"]) == 0
    assert int(row2["dangerous_count_inclusive"]) == 0


def test_cliffs_delta_counts_strict_comparisons_and_keeps_ties_neutral():
    left = pd.Series([1.0, 2.0, 2.0, 4.0, np.nan])
    right = pd.Series([1.0, 2.0, 3.0])
    assert stats_core.cliffs_delta(left, right) == 1 / 12
    assert stats_core.cliffs_delta(right, left) == -1 / 12
    assert stats_core.cliffs_delta(left, left) == 0.0
    assert stats_core.cliffs_delta(left, pd.Series([np.nan])) == 0.0


def test_consensus_and_dangerous_statistics_reuse_prepared_metrics(monkeypatch):
    samples = pd.DataFrame({"sample_id": [1, 2, 3], "type_slug": ["banker", "banker", "rat"]})
    declarations = pd.DataFrame({
        "sample_id": [1, 1, 2, 3],
        "permission_string": ["a", "b", "a", "a"],
        "protection_level": ["DANGEROUS", "UNKNOWN", "DANGEROUS", "NORMAL"],
    })
    consensus = pd.DataFrame({
        "sample_id": [1, 2, 3], "vendor_count": [10, 10, 10],
        "consensus_score_all_vendors": [0.7, 0.8, 0.5],
    })
    metrics = stats.build_sample_level_permission_metrics(samples, declarations)
    kwargs = {"spearman_with_bootstrap_ci": lambda x, y: (0.0, 0.5, -0.1, 0.1)}
    expected_corr, expected_text = stats.build_consensus_correlation_report(
        samples, declarations, consensus, "run", **kwargs
    )
    expected_tests = stats.build_dangerous_stats_tests(samples, declarations, "run")

    def unexpected_recalculation(*_args):
        pytest.fail("The supplied metrics should be reused")

    monkeypatch.setattr(stats, "build_sample_level_permission_metrics", unexpected_recalculation)
    corr, text = stats.build_consensus_correlation_report(
        samples, declarations, consensus, "run", sample_metrics_df=metrics, **kwargs
    )
    stats_tests = stats.build_dangerous_stats_tests(samples, declarations, "run", sample_metrics_df=metrics)
    pd.testing.assert_frame_equal(corr, expected_corr)
    assert text == expected_text
    pd.testing.assert_frame_equal(stats_tests, expected_tests)


def test_banker_family_pattern_clusters_produces_assignments():
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 10, 20, 20],
            "type_slug": ["banker", "banker", "banker", "banker"],
        }
    )
    family_profiles_df = pd.DataFrame(
        {
            "run_id": ["r"] * 4,
            "family_id": [10, 10, 20, 20],
            "family_canonical": ["fam_a", "fam_a", "fam_b", "fam_b"],
            "profile_scope": ["appendix", "appendix", "appendix", "appendix"],
            "permission": ["p1", "p2", "p1", "p2"],
            "prevalence": [0.9, 0.1, 0.2, 0.8],
            "sample_count": [30, 30, 35, 35],
        }
    )

    assignments_df, profiles_df = report_stage._build_banker_family_pattern_clusters(
        sample_core_df=sample_core_df,
        family_profiles_df=family_profiles_df,
        run_id="r",
    )

    assert not assignments_df.empty
    assert set(assignments_df["family_id"].tolist()) == {10, 20}
    assert "cluster_id" in assignments_df.columns
    assert not profiles_df.empty


def test_build_family_permission_profiles_excludes_appendix_duplicates() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5, 6],
            "family_id": [10, 10, 20, 20, 30, 30],
            "family_canonical": ["DoNot", "DoNot", "Gigabud", "Gigabud", "Copybara", "Copybara"],
            "type_slug": ["spyware", "spyware", "banker", "banker", "banker", "banker"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5, 6],
            "android.permission.internet": [1, 1, 1, 1, 1, 0],
            "android.permission.read_sms": [0, 0, 1, 1, 0, 0],
        }
    )

    original_selector = report_stage._select_visual_families
    report_stage._select_visual_families = lambda **_kwargs: ["DoNot", "Gigabud"]
    try:
        profiles_df, _entropy_df = report_stage._build_family_permission_profiles(
            sample_core_df=sample_core_df,
            permission_matrix_df=permission_matrix_df,
            run_id="r",
        )
    finally:
        report_stage._select_visual_families = original_selector

    scope_map = profiles_df.groupby("family_canonical")["profile_scope"].unique().to_dict()
    assert set(scope_map["DoNot"]) == {"main"}
    assert set(scope_map["Gigabud"]) == {"main"}


def test_build_generic_vs_non_generic_summary_skips_effect_size_without_generic_group() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "type_slug": ["banker", "rat"],
            "family_id": [10, 20],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 2],
            "permission_string": ["a", "b", "a"],
            "protection_level": ["DANGEROUS", "NORMAL", "DANGEROUS"],
        }
    )
    permission_matrix_df = pd.DataFrame({"sample_id": [1, 2], "a": [1, 1], "b": [1, 0]})
    consensus_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "vendor_count": [10, 10],
            "consensus_score_all_vendors": [0.8, 0.6],
        }
    )

    out = report_stage._build_generic_vs_non_generic_summary(
        sample_core_df=sample_core_df,
        permission_rows_df=permission_rows_df,
        permission_matrix_df=permission_matrix_df,
        consensus_df=consensus_df,
        run_id="r",
    )

    assert set(out["group"].tolist()) == {"unresolved"}


def test_build_generic_vs_non_generic_summary_uses_governed_tier_contract() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, None, None, None],
            "family_canonical": ["DoNot", "", "", ""],
            "type_slug": ["spyware", "rat", "banker", "unknown"],
            "category_primary": ["trojan", "", "", "malware"],
            "category_subtype": ["spyware", "", "trojan", ""],
            "sample_label_kind": [
                "family_or_common_name",
                "family_or_common_name",
                "family_or_common_name",
                "unclassified",
            ],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "permission_string": ["a", "a", "b", "c"],
            "protection_level": ["DANGEROUS", "DANGEROUS", "NORMAL", "UNKNOWN"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {"sample_id": [1, 2, 3, 4], "a": [1, 1, 0, 0], "b": [0, 0, 1, 0], "c": [0, 0, 0, 1]}
    )
    consensus_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "vendor_count": [10, 10, 10, 10],
            "consensus_score_all_vendors": [0.9, 0.7, 0.5, 0.2],
        }
    )

    out = report_stage._build_generic_vs_non_generic_summary(
        sample_core_df=sample_core_df,
        permission_rows_df=permission_rows_df,
        permission_matrix_df=permission_matrix_df,
        consensus_df=consensus_df,
        run_id="r",
    )

    assert set(out["group"].tolist()) == {"non_generic", "generic_or_coarse", "unresolved", "effect_size"}
    counts = dict(zip(out["group"], out["sample_count"]))
    assert counts["non_generic"] == 1
    assert counts["generic_or_coarse"] == 2
    assert counts["unresolved"] == 1


def test_build_generic_definition_audit_uses_governed_tier_contract() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 11, None, None],
            "family_canonical": ["DoNot", "Gigabud", "", ""],
            "type_slug": ["spyware", "banker", "rat", "unknown"],
            "category_primary": ["trojan", "trojan", "", "malware"],
            "category_subtype": ["spyware", "banker", "", ""],
            "sample_label_kind": [
                "family_or_common_name",
                "family_or_common_name",
                "family_or_common_name",
                "unclassified",
            ],
        }
    )
    family_support_df = pd.DataFrame({"family_id": [10, 11], "sample_count": [40, 5]})
    consensus_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "consensus_score_all_vendors": [0.95, 0.70, 0.40, 0.10],
            "consensus_entropy_all_vendors": [0.10, 0.20, 0.40, 0.80],
            "vendor_count": [10, 10, 10, 10],
        }
    )

    out = report_stage._build_generic_definition_audit(
        sample_core_df=sample_core_df,
        family_support_df=family_support_df,
        consensus_df=consensus_df,
        run_id="r",
    )
    metrics = dict(zip(out["metric"], out["value"]))

    assert metrics["major_family_count"] == 1
    assert metrics["minor_family_count"] == 1
    assert metrics["generic_or_coarse_count"] == 1
    assert metrics["unresolved_count"] == 1
    assert metrics["generic_low_support_overlap_count"] == 1
    assert metrics["unresolved_low_support_overlap_count"] == 1


def test_export_run_summary_onepager_includes_permission_pattern_sections(tmp_path: Path) -> None:
    coverage_df = pd.DataFrame([{"sample_count": 100, "pct_with_permission_rows": 0.97}])
    dangerous_df = pd.DataFrame([{"unknown_protection_rate": 0.12}, {"unknown_protection_rate": 0.20}])
    consensus_df = pd.DataFrame([{"low_vendor_count_flag": 0}, {"low_vendor_count_flag": 1}])
    discriminability_df = pd.DataFrame(
        [
            {"permission": "android.permission.read_call_log", "cramers_v": 0.66, "global_support": 658},
            {"permission": "android.permission.set_wallpaper", "cramers_v": 0.63, "global_support": 560},
        ]
    )
    type_entropy_df = pd.DataFrame(
        [
            {"type_slug": "banker", "sample_count": 80, "permission_entropy": 3.9, "effective_diversity": 50.2},
            {"type_slug": "rat", "sample_count": 20, "permission_entropy": 3.7, "effective_diversity": 43.3},
        ]
    )
    family_profiles_df = pd.DataFrame(
        [
            {"family_canonical": "Devixor", "sample_count": 40, "profile_scope": "main", "permission": "android.permission.read_sms", "prevalence": 1.0},
            {"family_canonical": "Devixor", "sample_count": 40, "profile_scope": "main", "permission": "android.permission.receive_sms", "prevalence": 0.95},
            {"family_canonical": "Devixor", "sample_count": 40, "profile_scope": "main", "permission": "android.permission.internet", "prevalence": 0.90},
        ]
    )
    type_capability_df = pd.DataFrame(
        [
            {"type_slug": "banker", "sample_count": 80, "capability_bundle": "sms_telephony", "prevalence": 0.88},
            {"type_slug": "banker", "sample_count": 80, "capability_bundle": "account_contact", "prevalence": 0.73},
            {"type_slug": "banker", "sample_count": 80, "capability_bundle": "network_c2", "prevalence": 0.95},
        ]
    )
    family_capability_df = pd.DataFrame(
        [
            {"family_canonical": "Devixor", "sample_count": 40, "capability_bundle": "sms_telephony", "prevalence": 0.97},
            {"family_canonical": "Devixor", "sample_count": 40, "capability_bundle": "network_c2", "prevalence": 0.94},
            {"family_canonical": "Devixor", "sample_count": 40, "capability_bundle": "account_contact", "prevalence": 0.76},
        ]
    )
    attack_hypotheses_df = pd.DataFrame(
        [
            {
                "group_kind": "type",
                "group_value": "banker",
                "sample_count": 80,
                "attack_id": "T1636.004",
                "attack_name": "Protected User Data: SMS Messages",
                "confidence": "strong_inference",
                "evidence_permissions": "android.permission.read_sms, android.permission.receive_sms",
                "matched_permission_count": 2,
                "evidence_prevalence_mean": 0.8,
            }
        ]
    )

    out = perm_bundle_exports.export_run_summary_onepager(
        run_id="r1",
        profile_id="android_malware_all_current",
        bundle_dir=tmp_path,
        coverage_df=coverage_df,
        dangerous_df=dangerous_df,
        consensus_df=consensus_df,
        bundle_metadata={"vendor_constrained_run_flag": False, "dataset_time_contract": {}},
        banker_enrichment_df=pd.DataFrame(),
        select_banker_summary_rows=lambda df, limit=5: df.head(limit),
        discriminability_df=discriminability_df,
        type_entropy_df=type_entropy_df,
        family_profiles_df=family_profiles_df,
        type_capability_df=type_capability_df,
        family_capability_df=family_capability_df,
        attack_hypotheses_df=attack_hypotheses_df,
    )

    text = Path(out).read_text(encoding="utf-8")
    assert "Top permission discriminators:" in text
    assert "Type permission patterns:" in text
    assert "Type capability bundles:" in text
    assert "Example family permission signatures:" in text
    assert "Example family capability bundles:" in text
    assert "Top ATT&CK-Mobile capability hypotheses:" in text
    assert "T1636.004" in text


def test_build_attack_mobile_hypotheses_finds_sms_and_discovery_signals() -> None:
    prevalence_df = pd.DataFrame(
        [
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.read_sms",
                "prevalence": 0.82,
                "pattern_score": 82.0,
                "pattern_level": 6,
                "pattern_label": "Moderate Pattern",
                "pattern_basis": "RAW_PERMISSION+TYPE_LEVEL",
                "pattern_confidence": "high",
                "pattern_reason": "prevalence-only evidence is capped",
            },
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.receive_sms",
                "prevalence": 0.77,
                "pattern_score": 77.0,
                "pattern_level": 6,
                "pattern_label": "Moderate Pattern",
                "pattern_basis": "RAW_PERMISSION+TYPE_LEVEL",
                "pattern_confidence": "high",
                "pattern_reason": "prevalence-only evidence is capped",
            },
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.read_contacts",
                "prevalence": 0.61,
                "pattern_score": 61.0,
                "pattern_level": 6,
                "pattern_label": "Moderate Pattern",
                "pattern_basis": "RAW_PERMISSION+TYPE_LEVEL",
                "pattern_confidence": "high",
                "pattern_reason": "prevalence-only evidence is capped",
            },
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.query_all_packages",
                "prevalence": 0.22,
                "pattern_score": 22.0,
                "pattern_level": 4,
                "pattern_label": "Very Weak Pattern",
                "pattern_basis": "RAW_PERMISSION+TYPE_LEVEL",
                "pattern_confidence": "moderate",
                "pattern_reason": "low prevalence",
            },
        ]
    )

    out = perm_attack_mapping.build_attack_mobile_hypotheses(
        prevalence_df=prevalence_df,
        run_id="r",
        group_field="type_slug",
        group_kind="type",
    )

    assert not out.empty
    got = {(row["group_value"], row["attack_id"]) for row in out.to_dict(orient="records")}
    assert ("banker", "T1636.004") in got
    assert ("banker", "T1636.003") in got
    assert ("banker", "T1418") in got
    sms_row = out[out["attack_id"] == "T1636.004"].iloc[0]
    assert sms_row["pattern_basis"] == "PERMISSION_CAPABILITY_HYPOTHESIS+TYPE_LEVEL"
    assert sms_row["pattern_label"] == "Moderate-Strong Pattern"
    assert sms_row["pattern_confidence"] == "high"
    assert "permission-derived hypothesis" in sms_row["pattern_reason"]
    assert "relationship_semantics=capability_hypothesis" in sms_row["pattern_reason"]
    assert sms_row["confidence"] is None
    assert not sms_row["technique_observed"]


def test_build_attack_mobile_hypotheses_falls_back_when_pattern_fields_are_missing() -> None:
    prevalence_df = pd.DataFrame(
        [
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.read_sms",
                "prevalence": 0.82,
            },
            {
                "type_slug": "banker",
                "sample_count": 50,
                "permission": "android.permission.receive_sms",
                "prevalence": 0.77,
            },
        ]
    )

    out = perm_attack_mapping.build_attack_mobile_hypotheses(
        prevalence_df=prevalence_df,
        run_id="r",
        group_field="type_slug",
        group_kind="type",
    )

    assert not out.empty
    sms_row = out[out["attack_id"] == "T1636.004"].iloc[0]
    assert sms_row["pattern_basis"] == "PERMISSION_CAPABILITY_HYPOTHESIS+TYPE_LEVEL"
    assert sms_row["pattern_label"] == "Moderate-Strong Pattern"
    assert sms_row["pattern_confidence"] == "high"


def test_build_type_capability_bundle_prevalence_reports_expected_bundles() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "type_slug": ["banker", "banker", "rat"],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 2, 3, 3],
            "permission_string": [
                "android.permission.read_sms",
                "android.permission.internet",
                "android.permission.receive_sms",
                "android.permission.camera",
                "android.permission.record_audio",
            ],
        }
    )

    out = report_stage._build_type_capability_bundle_prevalence(
        sample_core_df=sample_core_df,
        permission_rows_df=permission_rows_df,
        run_id="r",
    )

    assert not out.empty
    by_key = {(row["type_slug"], row["capability_bundle"]): row for row in out.to_dict(orient="records")}
    assert ("banker", "sms_telephony") in by_key
    assert by_key[("banker", "sms_telephony")]["prevalence"] == 1.0
    assert ("banker", "network_c2") in by_key
    assert by_key[("banker", "network_c2")]["prevalence"] == 0.5
    assert ("rat", "surveillance_sensor") in by_key
    assert by_key[("rat", "surveillance_sensor")]["prevalence"] == 1.0


def test_build_permission_prevalence_by_type_outputs_expected_columns_and_counts() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "type_slug": ["banker", "banker", "rat"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "android.permission.read_sms": [1, 0, 0],
            "android.permission.camera": [0, 0, 1],
        }
    )

    out = report_stage._build_permission_prevalence_by_type(
        sample_core_df=sample_core_df,
        permission_matrix_df=permission_matrix_df,
    )

    assert {
        "type_slug",
        "permission",
        "n_samples",
        "permission_positive_count",
        "prevalence_pct",
    }.issubset(out.columns)
    banker_sms = out[
        (out["type_slug"] == "banker")
        & (out["permission"] == "android.permission.read_sms")
    ].iloc[0]
    assert int(banker_sms["n_samples"]) == 2
    assert int(banker_sms["permission_positive_count"]) == 1
    assert float(banker_sms["prevalence_pct"]) == 50.0


def test_build_permission_prevalence_by_family_marks_benchmark_eligibility() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 10, 10, 20],
            "family_canonical": ["Alpha", "Alpha", "Alpha", "Beta"],
            "type_slug": ["banker", "banker", "banker", "rat"],
            "category_primary": ["banker", "banker", "banker", "rat"],
            "category_subtype": ["", "", "", ""],
            "sample_label_kind": ["family_or_common_name"] * 4,
            "family_label_raw": ["Alpha", "Alpha", "Alpha", "Beta"],
            "vt_family_token": ["alpha", "alpha", "alpha", "beta"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "android.permission.read_sms": [1, 1, 0, 1],
        }
    )

    out = report_stage._build_permission_prevalence_by_family(
        sample_core_df=sample_core_df,
        permission_matrix_df=permission_matrix_df,
        benchmark_min_support=3,
    )

    assert {
        "family_canonical",
        "type_slug",
        "family_support",
        "permission",
        "positive_count",
        "prevalence_pct",
        "benchmark_eligible_n_ge_3",
    }.issubset(out.columns)
    alpha = out[out["family_canonical"] == "Alpha"].iloc[0]
    beta = out[out["family_canonical"] == "Beta"].iloc[0]
    assert bool(alpha["benchmark_eligible_n_ge_3"]) is True
    assert bool(beta["benchmark_eligible_n_ge_3"]) is False


def test_assign_permission_signal_keys_respects_behavior_and_scaffolding_lanes() -> None:
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 2, 3, 4, 5, 6, 7],
            "permission_string": [
                "android.permission.read_sms",
                "android.permission.bind_accessibility_service",
                "com.foo.dynamic_receiver_not_exported_permission",
                "com.anddoes.launcher.permission.update_count",
                "com.google.android.c2dm.permission.receive",
                "com.foo.dynamic_receiver_not_exported_permission_suffix",
                "dynamic_receiver_not_exported_permission",
                "com.google.example.dynamic_receiver_not_exported_permission",
            ],
            "permission_source": [
                "AOSP",
                "AOSP",
                "APP_DEFINED",
                "APP_DEFINED",
                "GOOGLE",
                "APP_DEFINED",
                "APP_DEFINED",
                "GOOGLE",
            ],
        }
    )
    out = report_stage._assign_permission_signal_keys(permission_rows_df)
    pairs = {(int(row["sample_id"]), str(row["signal_key"])) for _, row in out.iterrows()}
    assert (1, "sms") in pairs
    assert (1, "accessibility") in pairs
    assert (2, "app_defined_scaffolding") in pairs
    assert (3, "launcher_sdk_ecosystem_noise") in pairs
    assert (4, "google_gms_ecosystem") in pairs
    assert not any(sample_id in {5, 6} for sample_id, _signal in pairs)
    assert (7, "google_gms_ecosystem") in pairs
    assert (7, "app_defined_scaffolding") in pairs


def test_assign_permission_signal_keys_keeps_androidx_candidates_out_of_model() -> None:
    suffix = ".DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION"
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "permission_string": [
                f"com.example.accepted{suffix}",
                f"com.example.candidate{suffix}",
                f"com.example.raw{suffix}",
                f"com.example.malformed{suffix}tail",
            ],
            "permission_source": ["APP_DEFINED"] * 4,
            "governance_precedence": ["concept", "candidate", "", "candidate"],
            "effective_source_family_key": [
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "",
                "app_defined_dynamic_receiver_guard",
            ],
            "candidate_source_family_key": [
                "",
                "app_defined_dynamic_receiver_guard",
                "",
                "app_defined_dynamic_receiver_guard",
            ],
            "effective_review_lane": ["", "androidx_review", "", "androidx_review"],
            "effective_resolution_semantics": [
                "exact_concept",
                "candidate",
                "",
                "candidate",
            ],
        }
    )

    out = report_stage._assign_permission_signal_keys(permission_rows_df)
    scaffold = out[out["signal_key"].eq("app_defined_scaffolding")]
    assignments = {
        (
            int(row["sample_id"]),
            str(row["signal_evidence_tier"]),
            bool(row["assignment_model_eligible"]),
        )
        for _, row in scaffold.iterrows()
    }

    assert (1, "accepted_governance", True) in assignments
    assert (2, "candidate_governance", False) in assignments
    assert (3, "raw_pattern", False) in assignments
    assert not any(sample_id == 4 for sample_id, _tier, _eligible in assignments)


def test_assign_permission_signal_keys_uses_governance_lane_mappings() -> None:
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "permission_string": [
                "android.permission.allocate_aggressive",
                "com.example.permission.safe_access",
            ],
            "permission_source": ["UNKNOWN", "UNKNOWN"],
            "candidate_source_family_key": ["needs_source_validation", ""],
            "effective_source_family_key": ["", "oem_vendor_permission"],
            "effective_review_lane": ["source_validation_required", ""],
        }
    )
    out = report_stage._assign_permission_signal_keys(permission_rows_df)
    pairs = {(int(row["sample_id"]), str(row["signal_key"])) for _, row in out.iterrows()}

    assert (1, "aosp_hidden_privileged") in pairs
    assert (2, "oem_vendor_ecosystem") in pairs
    candidate = out[
        (out["sample_id"] == 1) & (out["signal_key"] == "aosp_hidden_privileged")
    ].iloc[0]
    accepted = out[
        (out["sample_id"] == 2) & (out["signal_key"] == "oem_vendor_ecosystem")
    ].iloc[0]
    assert candidate["signal_evidence_tier"] == "candidate_governance"
    assert bool(candidate["assignment_model_eligible"]) is False
    assert accepted["signal_evidence_tier"] == "accepted_governance"
    assert bool(accepted["assignment_model_eligible"]) is True


def test_build_signal_prevalence_by_type_separates_behavioral_and_model_only() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "type_slug": ["banker", "banker", "rat"],
        }
    )
    signal_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "signal_key": ["sms", "app_defined_scaffolding", "launcher_sdk_ecosystem_noise"],
        }
    )
    out = report_stage._build_signal_prevalence_by_type(
        sample_core_df=sample_core_df,
        permission_signal_rows_df=signal_rows_df,
    )
    sms = out[(out["type_slug"] == "banker") & (out["signal_key"] == "sms")].iloc[0]
    scaffold = out[
        (out["type_slug"] == "banker")
        & (out["signal_key"] == "app_defined_scaffolding")
    ].iloc[0]
    assert bool(sms["include_in_behavioral_claims"]) is True
    assert bool(scaffold["include_in_model_features"]) is True
    assert bool(scaffold["include_in_behavioral_claims"]) is False
    assert {"pattern_level", "pattern_label", "pattern_basis", "pattern_reason"}.issubset(out.columns)


def test_build_signal_prevalence_by_type_is_evidence_and_package_balanced() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5, 6],
            "type_slug": ["banker"] * 4 + ["rat", "rat"],
            "android_package_name": ["clone.pkg", "clone.pkg", "clone.pkg", "solo.pkg", None, ""],
        }
    )
    signal_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 5],
            "signal_key": ["app_defined_scaffolding"] * 3,
            "signal_evidence_tier": ["accepted_governance", "candidate_governance", "accepted_governance"],
            "assignment_model_eligible": [True, False, True],
        }
    )

    out = report_stage._build_signal_prevalence_by_type(
        sample_core_df=sample_core_df,
        permission_signal_rows_df=signal_rows_df,
    )
    row = out[
        (out["type_slug"] == "banker")
        & (out["signal_key"] == "app_defined_scaffolding")
    ].iloc[0]

    assert row["positive_count"] == 1
    assert row["observed_positive_count"] == 2
    assert row["candidate_positive_count"] == 1
    assert row["raw_pattern_positive_count"] == 0
    assert row["prevalence_pct"] == 25.0
    assert row["observed_prevalence_pct"] == 50.0
    assert row["known_package_count"] == 2
    assert row["largest_package_sample_share_pct"] == 75.0
    assert row["package_hhi"] == 0.625
    assert row["effective_package_count"] == 1.6
    assert row["package_positive_count"] == 1
    assert row["package_balanced_prevalence_pct"] == pytest.approx(16.666667)
    assert row["observed_package_balanced_prevalence_pct"] == pytest.approx(33.333333)
    assert row["sample_minus_package_balanced_pp"] == pytest.approx(8.333333)
    assert row["assignment_evidence_policy"] == "model_eligible_assignments_only"
    unknown_packages = out[(out["type_slug"] == "rat") & (out["signal_key"] == row["signal_key"])].iloc[0]
    assert unknown_packages["prevalence_pct"] == 50.0
    assert unknown_packages["known_package_sample_count"] == 0
    assert unknown_packages["package_positive_count"] == 0
    assert pd.isna(unknown_packages["package_balanced_prevalence_pct"])
    assert pd.isna(unknown_packages["observed_package_balanced_prevalence_pct"])


def test_signal_assignment_and_prevalence_use_supplied_snapshots(monkeypatch) -> None:
    def unexpected_lookup():
        pytest.fail("The stage's signal snapshots should supply the permissions contract")

    monkeypatch.setattr(signal_assignments, "signal_mapping_frame", unexpected_lookup)
    monkeypatch.setattr(signal_prevalence, "signal_catalog_frame", unexpected_lookup)
    mapping = pd.DataFrame([{
        "signal_key": "fixture_signal", "perm_name": "android.permission.SEND_SMS",
        "mapping_basis": "exact_permission",
    }])
    catalog = pd.DataFrame([{
        "signal_key": "fixture_signal", "display_name": "Fixture",
        "authority_lane": "behavior_safe_capability",
        "include_in_model_features": True, "include_in_behavioral_claims": True,
    }])
    samples = pd.DataFrame({
        "sample_id": [1, 2], "type_slug": ["banker", "banker"],
        "family_canonical": ["FixtureFamily", "FixtureFamily"], "family_id": [9, 9],
    })
    declarations = pd.DataFrame({
        "sample_id": [1, 1], "permission_string": ["android.permission.SEND_SMS"] * 2,
        "permission_source": ["ANDROID"] * 2,
    })
    assignments = report_stage._assign_permission_signal_keys(declarations, mapping_df=mapping)
    by_type = report_stage._build_signal_prevalence_by_type(samples, assignments, catalog_df=catalog)
    by_family = report_stage._build_signal_prevalence_by_family(samples, assignments, catalog_df=catalog)

    for table in (by_type, by_family):
        assert table["signal_key"].tolist() == ["fixture_signal"]
        assert table["observed_positive_count"].tolist() == [1]
        assert table["prevalence_pct"].tolist() == [50.0]


def test_signal_prevalence_contract_fails_closed_on_recombined_candidate_count() -> None:
    frame = pd.DataFrame(
        {
            "type_sample_count": [10],
            "positive_count": [6],
            "observed_positive_count": [5],
            "candidate_positive_count": [2],
            "raw_pattern_positive_count": [0],
            "prevalence_pct": [60.0],
            "observed_prevalence_pct": [50.0],
            "package_balanced_prevalence_pct": [40.0],
            "signal_evidence_contract_version": [
                report_stage.SIGNAL_EVIDENCE_CONTRACT_VERSION
            ],
            "assignment_evidence_policy": ["model_eligible_assignments_only"],
        }
    )

    with pytest.raises(ValueError, match="do not reconcile"):
        report_stage._validate_signal_prevalence_contract(
            frame,
            support_column="type_sample_count",
        )


def test_build_signal_evidence_review_queue_ranks_candidate_before_raw() -> None:
    common = {
        "signal_key": "app_defined_scaffolding",
        "signal_label": "App-Defined Scaffolding",
        "positive_count": 2,
        "observed_positive_count": 5,
        "prevalence_pct": 20.0,
        "observed_prevalence_pct": 50.0,
        "package_balanced_prevalence_pct": 15.0,
        "observed_package_balanced_prevalence_pct": 45.0,
        "sample_minus_package_balanced_pp": 5.0,
        "signal_evidence_contract_version": report_stage.SIGNAL_EVIDENCE_CONTRACT_VERSION,
        "assignment_evidence_policy": "model_eligible_assignments_only",
    }
    type_frame = pd.DataFrame(
        [
            {
                **common,
                "type_slug": "banker",
                "type_sample_count": 10,
                "candidate_positive_count": 4,
                "raw_pattern_positive_count": 0,
            }
        ]
    )
    family_frame = pd.DataFrame(
        [
            {
                **common,
                "family_canonical": "Alpha",
                "type_slug": "banker",
                "family_support": 10,
                "candidate_positive_count": 0,
                "raw_pattern_positive_count": 2,
            }
        ]
    )

    out = report_stage._build_signal_evidence_review_queue(
        type_frame,
        family_frame,
        run_id="review-run",
    )

    assert out["review_rank"].tolist() == [1, 2]
    assert out["group_kind"].tolist() == ["type", "family"]
    assert out.iloc[0]["candidate_prevalence_pct"] == 40.0
    assert out.iloc[1]["raw_pattern_prevalence_pct"] == 20.0
    assert set(out["assignment_evidence_policy"]) == {
        "model_eligible_assignments_only"
    }


def test_build_androidx_receiver_evidence_review_is_actionable_and_bounded() -> None:
    suffix = ".dynamic_receiver_not_exported_permission"
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5],
            "type_slug": ["banker", "banker", "dropper", "rat", "banker"],
            "android_package_name": [
                "app.one",
                "app.two",
                "com.bad",
                "com.accepted",
                "com.reviewed",
            ],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5],
            "permission_string": [
                f"com.example.shared{suffix}",
                f"com.example.shared{suffix}",
                f"com.bad{suffix}tail",
                f"com.accepted{suffix}",
                f"com.reviewed{suffix}",
            ],
            "permission_string_raw": [
                "com.example.Shared.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION",
                "com.example.shared.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION",
                "com.bad.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSIONtail",
                "com.accepted.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION",
                "com.reviewed.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION",
            ],
            "permission_source": ["APP_DEFINED"] * 5,
            "governance_precedence": [
                "candidate",
                "candidate",
                "candidate",
                "concept",
                "override",
            ],
            "effective_source_family_key": [
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "app_defined_custom_permission",
            ],
            "candidate_source_family_key": [
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "",
                "",
            ],
            "effective_resolution_semantics": [
                "candidate",
                "candidate",
                "candidate",
                "exact_concept",
                "override:app_defined",
            ],
        }
    )

    out = report_stage._build_androidx_receiver_evidence_review(
        permission_rows_df,
        sample_core_df,
        run_id="androidx-review",
    )

    assert out["review_rank"].tolist() == [1, 2]
    candidate = out.iloc[0]
    malformed = out.iloc[1]
    assert candidate["evidence_tier"] == "candidate_governance"
    assert candidate["observation_count"] == 2
    assert candidate["sample_count"] == 2
    assert candidate["known_package_count"] == 2
    assert candidate["raw_token_variant_count"] == 2
    assert candidate["template_example_observations"] == 2
    assert malformed["evidence_tier"] == "malformed_raw_pattern"
    assert malformed["morphology"] == "trailing_extension"
    assert malformed["package_exact_observations"] == 1
    assert set(out["signal_evidence_contract_version"]) == {
        report_stage.SIGNAL_EVIDENCE_CONTRACT_VERSION
    }


def test_build_signal_prevalence_by_family_marks_benchmark_eligibility() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 10, 10, 20],
            "family_canonical": ["Alpha", "Alpha", "Alpha", "Beta"],
            "type_slug": ["banker", "banker", "banker", "rat"],
            "category_primary": ["banker", "banker", "banker", "rat"],
            "category_subtype": ["", "", "", ""],
            "sample_label_kind": ["family_or_common_name"] * 4,
            "family_label_raw": ["Alpha", "Alpha", "Alpha", "Beta"],
            "vt_family_token": ["alpha", "alpha", "alpha", "beta"],
            "android_package_name": ["alpha.clone", "alpha.clone", "alpha.solo", "beta.one"],
        }
    )
    signal_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "signal_key": ["sms", "sms", "app_defined_scaffolding", "sms"],
        }
    )
    out = report_stage._build_signal_prevalence_by_family(
        sample_core_df=sample_core_df,
        permission_signal_rows_df=signal_rows_df,
        benchmark_min_support=3,
    )
    alpha = out[(out["family_canonical"] == "Alpha") & (out["signal_key"] == "sms")].iloc[0]
    beta = out[(out["family_canonical"] == "Beta") & (out["signal_key"] == "sms")].iloc[0]
    assert bool(alpha["benchmark_eligible_n_ge_3"]) is True
    assert bool(beta["benchmark_eligible_n_ge_3"]) is False
    assert alpha["known_package_count"] == 2
    assert alpha["package_balanced_prevalence_pct"] == 50.0
    assert alpha["sample_minus_package_balanced_pp"] == pytest.approx(16.666667)
    assert beta["pattern_label"] == "Trace Pattern"


def test_filter_behavior_safe_signals_excludes_model_only_rows() -> None:
    df = pd.DataFrame(
        {
            "signal_key": ["sms", "app_defined_scaffolding"],
            "include_in_behavioral_claims": [True, False],
            "prevalence_pct": [50.0, 75.0],
        }
    )
    out = report_stage._filter_behavior_safe_signals(df)

    assert out["signal_key"].tolist() == ["sms"]


def test_build_permission_signal_governance_coverage_counts_lane_presence() -> None:
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 1, 2],
            "permission_string": ["a", "b", "c"],
            "effective_source_family_key": ["oem_vendor_permission", "", ""],
            "candidate_source_family_key": ["", "needs_source_validation", ""],
            "effective_review_lane": ["", "", "source_validation_required"],
            "effective_resolution_semantics": ["x", "", ""],
        }
    )
    signal_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "signal_key": ["oem_vendor_ecosystem", "aosp_hidden_privileged"],
        }
    )

    out = report_stage._build_permission_signal_governance_coverage(
        permission_rows_df,
        signal_rows_df,
        run_id="r1",
    )
    metrics = dict(zip(out["metric"], out["value"]))

    assert metrics["permission_row_count"] == 3
    assert metrics["rows_with_effective_lane"] == 1
    assert metrics["rows_with_candidate_lane"] == 1
    assert metrics["rows_with_review_lane"] == 1
    assert metrics["rows_with_any_governance_lane"] == 3
    assert metrics["signal_assignment_pairs"] == 2


def test_permission_signal_governance_coverage_separates_androidx_evidence_tiers() -> None:
    suffix = ".DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION"
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4, 5],
            "permission_string": [
                f"com.example.effective{suffix}",
                f"com.example.candidate{suffix}",
                f"com.example.shapeonly{suffix}",
                f"com.example.malformed{suffix}tail",
                f"com.example.overlap{suffix}",
            ],
            "effective_source_family_key": [
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
                "",
                "app_defined_dynamic_receiver_guard",
                "app_defined_dynamic_receiver_guard",
            ],
            "governance_precedence": [
                "concept",
                "candidate",
                "candidate",
                "concept",
                "concept",
            ],
            "candidate_source_family_key": [
                "",
                "app_defined_dynamic_receiver_guard",
                "",
                "",
                "app_defined_dynamic_receiver_guard",
            ],
            "effective_review_lane": ["", "androidx_review", "", "", "androidx_review"],
            "effective_resolution_semantics": [
                "accepted",
                "candidate",
                "",
                "",
                "accepted_with_candidate_overlap",
            ],
        }
    )
    signal_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 5, 5],
            "signal_key": ["app_defined_scaffolding"] * 5,
            "signal_evidence_tier": [
                "accepted_governance",
                "candidate_governance",
                "raw_pattern",
                "accepted_governance",
                "candidate_governance",
            ],
            "assignment_model_eligible": [True, False, False, True, False],
        }
    )

    out = report_stage._build_permission_signal_governance_coverage(
        permission_rows_df,
        signal_rows_df,
        run_id="androidx-run",
    )
    metrics = dict(zip(out["metric"], out["value"]))

    assert metrics["androidx_guard_shape_rows"] == 4
    assert metrics["androidx_guard_effective_rows"] == 2
    assert metrics["androidx_guard_candidate_rows"] == 2
    assert metrics["androidx_guard_candidate_only_rows"] == 1
    assert metrics["androidx_guard_effective_candidate_overlap_rows"] == 1
    assert metrics["androidx_guard_shape_only_rows"] == 1
    assert metrics["androidx_guard_lane_shape_mismatch_rows"] == 1
    assert metrics["candidate_signal_assignment_pairs"] == 2
    assert metrics["candidate_model_eligible_pairs"] == 0
    assert metrics["raw_pattern_signal_assignment_pairs"] == 1
    assert metrics["raw_pattern_model_eligible_pairs"] == 0


def test_family_support_distribution_uses_family_target_surface_and_marks_benchmark_eligibility() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 10, 10, -1],
            "family_canonical": ["Alpha", "Alpha", "Alpha", ""],
            "type_slug": ["banker", "banker", "banker", ""],
            "category_primary": ["banker", "banker", "banker", ""],
            "category_subtype": ["", "", "", ""],
            "sample_label_kind": ["family_or_common_name", "family_or_common_name", "family_or_common_name", "hash_like"],
            "family_label_raw": ["Alpha", "Alpha", "Alpha", "unknown"],
            "vt_family_token": ["alpha", "alpha", "alpha", ""],
        }
    )

    out = report_stage._build_family_support_distribution(sample_core_df, run_id="r1")

    assert len(out) == 1
    row = out.iloc[0]
    assert row["family_canonical"] == "Alpha"
    assert bool(row["benchmark_eligible_n_ge_3"]) is True


def test_family_permission_profiles_include_type_and_benchmark_context(monkeypatch) -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "family_id": [10, 10, 10],
            "family_canonical": ["Alpha", "Alpha", "Alpha"],
            "type_slug": ["banker", "banker", "banker"],
            "category_primary": ["banker", "banker", "banker"],
            "category_subtype": ["", "", ""],
            "sample_label_kind": ["family_or_common_name"] * 3,
            "family_label_raw": ["Alpha", "Alpha", "Alpha"],
            "vt_family_token": ["alpha", "alpha", "alpha"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "android.permission.read_sms": [1, 1, 0],
        }
    )
    monkeypatch.setattr(report_stage, "_select_visual_families", lambda sample_core_df: ["Alpha"])

    profiles_df, entropy_df = report_stage._build_family_permission_profiles(
        sample_core_df=sample_core_df,
        permission_matrix_df=permission_matrix_df,
        run_id="r1",
    )

    assert {"type_slug", "benchmark_eligible_n_ge_3"}.issubset(profiles_df.columns)
    assert {"type_slug", "benchmark_eligible_n_ge_3"}.issubset(entropy_df.columns)
    assert profiles_df["type_slug"].eq("banker").all()
    assert profiles_df["benchmark_eligible_n_ge_3"].astype(bool).all()
    assert {
        "pattern_score",
        "pattern_level",
        "pattern_label",
        "pattern_basis",
        "pattern_confidence",
        "pattern_reason",
    }.issubset(profiles_df.columns)
    assert set(profiles_df["pattern_basis"]) == {"RAW_PERMISSION+FAMILY_LEVEL"}


def test_build_permission_enrichment_outputs_expected_fields() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "family_id": [10, 10, 20, 20],
            "family_canonical": ["Alpha", "Alpha", "Beta", "Beta"],
            "type_slug": ["banker", "banker", "rat", "rat"],
            "category_primary": ["banker", "banker", "rat", "rat"],
            "category_subtype": ["", "", "", ""],
            "sample_label_kind": ["family_or_common_name"] * 4,
            "family_label_raw": ["Alpha", "Alpha", "Beta", "Beta"],
            "vt_family_token": ["alpha", "alpha", "beta", "beta"],
        }
    )
    permission_matrix_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3, 4],
            "android.permission.read_sms": [1, 1, 0, 0],
            "android.permission.camera": [0, 0, 1, 1],
        }
    )

    type_out = report_stage._build_permission_type_enrichment(
        sample_core_df=sample_core_df,
        permission_matrix_df=permission_matrix_df,
    )
    family_out = report_stage._build_permission_family_enrichment(
        sample_core_df=sample_core_df,
        permission_matrix_df=permission_matrix_df,
        benchmark_min_support=3,
    )

    assert {"q_value_fdr", "interpretation_bucket", "odds_ratio"}.issubset(type_out.columns)
    assert {
        "q_value_fdr",
        "interpretation_bucket",
        "odds_ratio",
        "benchmark_eligible_n_ge_3",
    }.issubset(family_out.columns)
    assert {
        "pattern_score",
        "pattern_level",
        "pattern_label",
        "pattern_basis",
        "pattern_confidence",
        "pattern_reason",
    }.issubset(type_out.columns)
    assert {
        "pattern_score",
        "pattern_level",
        "pattern_label",
        "pattern_basis",
        "pattern_confidence",
        "pattern_reason",
    }.issubset(family_out.columns)


def test_vectorized_chi2_p_values_match_scalar_contract() -> None:
    """Enrichment batching must retain the existing no-correction p-values."""
    a = np.array([2, 0, 4, 1])
    b = np.array([3, 5, 0, 1])
    c = np.array([1, 2, 3, 0])
    d = np.array([4, 3, 1, 0])

    actual = report_stage._chi2_2x2_p_values(a, b, c, d)
    expected = np.array(
        [report_stage._chi2_2x2_p_and_v(int(xa), int(xb), int(xc), int(xd))[0] for xa, xb, xc, xd in zip(a, b, c, d)]
    )

    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def test_permission_pattern_framework_emits_no_pattern_and_conflicting_evidence() -> None:
    no_pattern = perm_pattern_framework.classify_enrichment_pattern(
        subject_prevalence_pct=0.0,
        background_prevalence_pct=0.0,
        odds_ratio=1.0,
        q_value=1.0,
        support=12,
        basis="type_enrichment_vs_rest",
    )
    conflicting = perm_pattern_framework.classify_enrichment_pattern(
        subject_prevalence_pct=48.0,
        background_prevalence_pct=44.0,
        odds_ratio=1.08,
        q_value=0.41,
        support=12,
        basis="type_enrichment_vs_rest",
    )

    assert no_pattern["pattern_level"] == 0
    assert no_pattern["pattern_label"] == "Null / Absent Pattern"
    assert conflicting["pattern_level"] == 2
    assert conflicting["pattern_label"] == "Very Weak Pattern"


def test_permission_pattern_framework_caps_prevalence_only_strength_and_separates_confidence() -> None:
    out = perm_pattern_framework.classify_prevalence_pattern(
        prevalence_pct=100.0,
        positive_count=12,
        group_support=12,
        basis="permission_prevalence_by_type",
    )

    assert out["pattern_level"] == 6
    assert out["pattern_label"] == "Moderate-Strong Pattern"
    assert out["pattern_score"] == 100.0
    assert out["pattern_basis"] == "RAW_PERMISSION+TYPE_LEVEL"
    assert out["pattern_confidence"] == "high"
    assert "capped" in out["pattern_reason"]


def test_permission_pattern_framework_keeps_small_support_prevalence_confidence_below_high() -> None:
    out = perm_pattern_framework.classify_prevalence_pattern(
        prevalence_pct=100.0,
        positive_count=3,
        group_support=3,
        basis="signal_prevalence_by_family",
    )

    assert out["pattern_level"] == 6
    assert out["pattern_basis"] == "PERMISSION_GROUP+FAMILY_LEVEL"
    assert out["pattern_confidence"] in {"moderate", "low", "very_low"}


def test_type_capability_bundle_prevalence_carries_pattern_contract() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "type_slug": ["banker", "banker", "rat"],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "permission_string": [
                "android.permission.read_sms",
                "android.permission.receive_sms",
                "android.permission.internet",
            ],
        }
    )

    out = report_stage._build_type_capability_bundle_prevalence(
        sample_core_df=sample_core_df,
        permission_rows_df=permission_rows_df,
        run_id="r1",
    )

    assert {
        "pattern_score",
        "pattern_level",
        "pattern_label",
        "pattern_basis",
        "pattern_confidence",
        "pattern_reason",
    }.issubset(out.columns)
    assert set(out["pattern_basis"]) == {"CAPABILITY+TYPE_LEVEL"}


def test_family_capability_bundle_profiles_carry_pattern_contract(monkeypatch) -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2, 3],
            "family_id": [10, 10, 10],
            "family_canonical": ["Alpha", "Alpha", "Alpha"],
            "type_slug": ["banker", "banker", "banker"],
            "category_primary": ["banker", "banker", "banker"],
            "category_subtype": ["", "", ""],
            "sample_label_kind": ["family_or_common_name"] * 3,
            "family_label_raw": ["Alpha", "Alpha", "Alpha"],
            "vt_family_token": ["alpha", "alpha", "alpha"],
        }
    )
    permission_rows_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "permission_string": [
                "android.permission.read_sms",
                "android.permission.receive_sms",
            ],
        }
    )
    monkeypatch.setattr(report_stage, "_select_visual_families", lambda sample_core_df: ["Alpha"])
    out = report_stage._build_family_capability_bundle_profiles(
        sample_core_df=sample_core_df,
        permission_rows_df=permission_rows_df,
        run_id="r1",
    )

    assert {
        "pattern_score",
        "pattern_level",
        "pattern_label",
        "pattern_basis",
        "pattern_confidence",
        "pattern_reason",
    }.issubset(out.columns)
    assert set(out["pattern_basis"]) == {"CAPABILITY+FAMILY_LEVEL"}


def test_export_permission_pattern_summary_mentions_required_sections(tmp_path: Path) -> None:
    prevalence_by_type_df = pd.DataFrame(
        [
            {
                "type_slug": "banker",
                "permission": "android.permission.read_sms",
                "n_samples": 5,
                "permission_positive_count": 4,
                "prevalence_pct": 80.0,
            }
        ]
    )
    prevalence_by_family_df = pd.DataFrame(
        [
            {
                "family_canonical": "Alpha",
                "type_slug": "banker",
                "family_support": 5,
                "permission": "android.permission.read_sms",
                "positive_count": 4,
                "prevalence_pct": 80.0,
                "benchmark_eligible_n_ge_3": True,
            },
            {
                "family_canonical": "Tiny",
                "type_slug": "banker",
                "family_support": 2,
                "permission": "android.permission.read_sms",
                "positive_count": 1,
                "prevalence_pct": 50.0,
                "benchmark_eligible_n_ge_3": False,
            },
        ]
    )
    signal_prevalence_by_type_df = pd.DataFrame(
        [
            {
                "type_slug": "banker",
                "signal_key": "sms",
                "signal_label": "SMS",
                "authority_lane": "behavior_safe_capability",
                "include_in_model_features": True,
                "include_in_behavioral_claims": True,
                "type_sample_count": 5,
                "positive_count": 4,
                "prevalence_pct": 80.0,
            },
            {
                "type_slug": "banker",
                "signal_key": "app_defined_scaffolding",
                "signal_label": "App-Defined Scaffolding",
                "authority_lane": "app_scaffolding",
                "include_in_model_features": True,
                "include_in_behavioral_claims": False,
                "type_sample_count": 5,
                "positive_count": 1,
                "observed_positive_count": 2,
                "candidate_positive_count": 1,
                "raw_pattern_positive_count": 0,
                "prevalence_pct": 20.0,
                "observed_prevalence_pct": 40.0,
                "package_balanced_prevalence_pct": 15.0,
            },
        ]
    )
    signal_prevalence_by_family_df = pd.DataFrame(
        [
            {
                "family_canonical": "Alpha",
                "type_slug": "banker",
                "family_support": 5,
                "benchmark_eligible_n_ge_3": True,
                "signal_key": "sms",
                "signal_label": "SMS",
                "authority_lane": "behavior_safe_capability",
                "include_in_model_features": True,
                "include_in_behavioral_claims": True,
                "positive_count": 4,
                "prevalence_pct": 80.0,
            }
        ]
    )
    type_enrichment_df = pd.DataFrame(
        [
            {
                "permission": "android.permission.read_sms",
                "type_slug": "banker",
                "type_prevalence_pct": 80.0,
                "non_type_prevalence_pct": 10.0,
                "odds_ratio": 5.0,
                "p_value": 0.001,
                "q_value_fdr": 0.005,
                "interpretation_bucket": "strong_enriched",
            }
        ]
    )
    family_enrichment_df = pd.DataFrame(
        [
            {
                "permission": "android.permission.read_sms",
                "family_canonical": "Alpha",
                "type_slug": "banker",
                "family_support": 5,
                "family_prevalence_pct": 80.0,
                "non_family_prevalence_pct": 10.0,
                "odds_ratio": 5.0,
                "p_value": 0.001,
                "q_value_fdr": 0.005,
                "benchmark_eligible_n_ge_3": True,
                "interpretation_bucket": "strong_enriched",
            }
        ]
    )
    family_similarity_df = pd.DataFrame(
        [
            {
                "family_a": "Alpha",
                "family_b": "Beta",
                "type_a": "banker",
                "type_b": "banker",
                "support_a": 5,
                "support_b": 4,
                "jaccard_similarity": 0.8,
                "cosine_similarity": 0.9,
                "spearman_correlation": 0.7,
                "same_type_flag": True,
            }
        ]
    )
    family_signal_similarity_df = pd.DataFrame(
        [
            {
                "family_a": "Alpha",
                "family_b": "Beta",
                "type_a": "banker",
                "type_b": "banker",
                "support_a": 5,
                "support_b": 4,
                "jaccard_similarity": 1.0,
                "cosine_similarity": 1.0,
                "spearman_correlation": 1.0,
                "same_type_flag": True,
            }
        ]
    )
    signal_governance_coverage_df = pd.DataFrame(
        [
            {"metric": "permission_row_count", "value": 25},
            {"metric": "rows_with_any_governance_lane", "value": 24},
            {"metric": "rows_with_effective_lane", "value": 22},
            {"metric": "rows_with_candidate_lane", "value": 3},
            {"metric": "signal_assignment_pairs", "value": 10},
            {"metric": "candidate_signal_assignment_pairs", "value": 3},
            {"metric": "candidate_model_eligible_pairs", "value": 0},
            {"metric": "raw_pattern_signal_assignment_pairs", "value": 1},
            {"metric": "raw_pattern_model_eligible_pairs", "value": 0},
        ]
    )
    attack_hypotheses_df = pd.DataFrame(
        [
            {
                "group_kind": "type",
                "group_value": "banker",
                "attack_id": "T1636.004",
                "attack_name": "Protected User Data: SMS Messages",
                "confidence": "direct",
                "matched_permission_count": 2,
            }
        ]
    )
    generic_summary_df = pd.DataFrame(
        [
            {
                "group": "generic_or_coarse",
                "sample_count": 10,
                "permission_entropy_mean": 1.2,
                "dangerous_count_strict_mean": 2.5,
            }
        ]
    )
    temporal_pattern_df = pd.DataFrame(
        [
            {
                "period_quarter": "2025-Q2",
                "permission": "android.permission.read_sms",
                "prevalence_pct": 80.0,
                "banker_sample_count": 5,
                "pattern_label": "Moderate Pattern",
                "pattern_confidence": "moderate",
            }
        ]
    )

    out = perm_bundle_exports.export_permission_pattern_summary(
        run_id="r1",
        bundle_dir=tmp_path,
        prevalence_by_type_df=prevalence_by_type_df,
        prevalence_by_family_df=prevalence_by_family_df,
        signal_prevalence_by_type_df=signal_prevalence_by_type_df,
        signal_prevalence_by_type_behavior_safe_df=signal_prevalence_by_type_df[
            signal_prevalence_by_type_df["include_in_behavioral_claims"].astype(bool)
        ].copy(),
        signal_prevalence_by_family_df=signal_prevalence_by_family_df,
        signal_prevalence_by_family_behavior_safe_df=signal_prevalence_by_family_df[
            signal_prevalence_by_family_df["include_in_behavioral_claims"].astype(bool)
        ].copy(),
        family_signal_similarity_df=family_signal_similarity_df,
        family_signal_similarity_behavior_safe_df=family_signal_similarity_df.copy(),
        signal_governance_coverage_df=signal_governance_coverage_df,
        type_enrichment_df=type_enrichment_df,
        family_enrichment_df=family_enrichment_df,
        family_similarity_df=family_similarity_df,
        attack_hypotheses_df=attack_hypotheses_df,
        generic_summary_df=generic_summary_df,
        temporal_pattern_df=temporal_pattern_df,
    )

    text = Path(out).read_text(encoding="utf-8")
    assert "Broad corpus signal" in text
    assert "Type-level signal" in text
    assert "Signal-group interpretation" in text
    assert "Candidate/raw signal evidence excluded from model-positive prevalence" in text
    assert "candidate_samples=1" in text
    assert "model-eligible=20.0%" in text
    assert "Governance coverage" in text
    assert "Candidate assignment pairs: 3; model-eligible: 0" in text
    assert "These counts describe how much of the permission surface carried live governance lane metadata" in text
    assert "Benchmark-eligible family signal" in text
    assert "Secondary mixed-signal family groups" in text
    assert "Top benchmark-eligible behavior-safe family signal groups" in text
    assert "Temporal banker permission signals" in text
    assert "Latest-quarter banker permission patterns" in text
    assert "Family-within-type clusters" in text
    assert "Secondary mixed-signal family signal-group pairs" in text
    assert "Closest same-type behavior-safe family signal-group pairs" in text
    assert "Exclusions and caution lanes" in text
    assert "Treat behavior-safe signal tables as the primary interpretation surface" in text
    assert "Taxonomy anomalies" in text
    assert "Candidate MITRE ATT&CK capability hypothesis mappings" in text
    assert "permission-derived capability hypotheses only" in text.lower()
    assert "static declared-capability signals" in text


@pytest.mark.heavy
def test_export_banker_trends_line_plot_latest_only_when_run_scoped_disabled(
    monkeypatch,
    tmp_path: Path,
):
    pytest.importorskip("matplotlib")
    trends_df = pd.DataFrame(
        {
            "period_quarter": ["2025Q1", "2025Q2"],
            "banker_sample_count": [10, 12],
            "banker_bind_accessibility_service_prevalence": [0.10, 0.12],
            "banker_system_alert_window_prevalence": [0.15, 0.18],
            "banker_request_install_packages_prevalence": [0.08, 0.11],
            "banker_read_sms_prevalence": [0.25, 0.27],
            "banker_receive_sms_prevalence": [0.22, 0.21],
            "banker_send_sms_prevalence": [0.30, 0.33],
        }
    )
    monkeypatch.setattr(perm_trends_reporting_support, "write_run_scoped_permission_artifacts", lambda: False)

    out = report_stage._export_banker_trends_line_plot(
        trends_df=trends_df,
        run_id="r123",
        bundle_dir=tmp_path,
    )

    assert out is not None
    assert Path(out).name == "banker_permission_trends_over_time.latest.png"
    assert (tmp_path / "figures" / "banker_permission_trends_over_time.latest.png").exists()
    assert not (tmp_path / "figures" / "banker_permission_trends_over_time_r123.png").exists()


@pytest.mark.heavy
def test_export_banker_trends_line_plot_writes_run_scoped_when_enabled(
    monkeypatch,
    tmp_path: Path,
):
    pytest.importorskip("matplotlib")
    trends_df = pd.DataFrame(
        {
            "period_quarter": ["2025Q1", "2025Q2"],
            "banker_sample_count": [10, 12],
            "banker_bind_accessibility_service_prevalence": [0.10, 0.12],
            "banker_system_alert_window_prevalence": [0.15, 0.18],
            "banker_request_install_packages_prevalence": [0.08, 0.11],
            "banker_read_sms_prevalence": [0.25, 0.27],
            "banker_receive_sms_prevalence": [0.22, 0.21],
            "banker_send_sms_prevalence": [0.30, 0.33],
        }
    )
    monkeypatch.setattr(perm_trends_reporting_support, "write_run_scoped_permission_artifacts", lambda: True)

    out = report_stage._export_banker_trends_line_plot(
        trends_df=trends_df,
        run_id="r123",
        bundle_dir=tmp_path,
    )

    assert out is not None
    assert Path(out).name == "banker_permission_trends_over_time_r123.png"
    assert (tmp_path / "figures" / "banker_permission_trends_over_time.latest.png").exists()
    assert (tmp_path / "figures" / "banker_permission_trends_over_time_r123.png").exists()


def test_prune_run_stamped_pngs_in_latest_bundle_removes_legacy_files(tmp_path: Path):
    bundle_dir = tmp_path / "paper_bundle_latest" / "permission_trends"
    bundle_dir.mkdir(parents=True)
    stale = bundle_dir / "type_permission_heatmap_20260303T153540Z__90e82c.png"
    keep = bundle_dir / "type_permission_heatmap.latest.png"
    stale.write_bytes(b"stale")
    keep.write_bytes(b"latest")

    removed = report_stage._prune_run_stamped_pngs_in_latest_bundle(bundle_dir)  # pylint: disable=protected-access

    assert str(stale) in removed
    assert not stale.exists()
    assert keep.exists()


def test_prune_run_stamped_pngs_skips_run_scoped_bundle(tmp_path: Path):
    bundle_dir = tmp_path / "paper_bundle_20260303T153540Z__90e82c" / "permission_trends"
    bundle_dir.mkdir(parents=True)
    stale = bundle_dir / "figures" / "type_permission_heatmap_20260303T153540Z__90e82c.png"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"stale")

    removed = report_stage._prune_run_stamped_pngs_in_latest_bundle(bundle_dir)  # pylint: disable=protected-access

    assert str(stale) in removed
    assert not stale.exists()


def test_export_helpers_write_to_grouped_subfolders(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(perm_trends_reporting_support, "write_run_scoped_permission_artifacts", lambda: False)
    df = pd.DataFrame({"a": [1]})
    csv_out = report_stage._export_df_with_latest(  # pylint: disable=protected-access
        df=df,
        run_id="r1",
        file_stem="sample_table",
        bundle_dir=tmp_path,
    )
    json_out = report_stage._export_json_with_latest(  # pylint: disable=protected-access
        payload={"x": 1},
        run_id="r1",
        file_stem="sample_contract",
        bundle_dir=tmp_path,
    )
    txt_out = report_stage._export_text_with_latest(  # pylint: disable=protected-access
        text="ok",
        run_id="r1",
        file_stem="sample_doc",
        bundle_dir=tmp_path,
    )

    assert Path(csv_out).parent.name == "tables"
    assert Path(json_out).parent.name == "contracts"
    assert Path(txt_out).parent.name == "docs"


def test_resolve_permission_bundle_dir_defaults_to_module_root(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(report_stage.app_config, "DEFAULT_OUTPUT_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(report_stage.app_config, "RUNTIME_RUN_ROOT", "", raising=False)

    out = report_stage._resolve_permission_bundle_dir("run123")  # pylint: disable=protected-access

    assert out == tmp_path / "runs" / "run123" / "bundles" / "permission_trends"
    assert "paper_bundle_latest" not in str(out)


def test_resolve_permission_bundle_dir_prefers_runtime_run_root(monkeypatch, tmp_path: Path):
    run_root = tmp_path / "runs" / "run123"
    monkeypatch.setattr(report_stage.app_config, "DEFAULT_OUTPUT_DIR", str(run_root), raising=False)
    monkeypatch.setattr(report_stage.app_config, "RUNTIME_RUN_ROOT", str(run_root), raising=False)

    out = report_stage._resolve_permission_bundle_dir("run123")  # pylint: disable=protected-access

    assert out == run_root / "bundles" / "permission_trends"


def test_publish_paths_resolves_runtime_run_root_without_stage_module_globals(monkeypatch, tmp_path: Path):
    """The extracted resolver owns its config dependency rather than relying on stage imports."""
    run_root = tmp_path / "runs" / "run123"
    monkeypatch.setattr(permission_publish_paths.app_config, "RUNTIME_RUN_ROOT", str(run_root), raising=False)
    monkeypatch.setattr(permission_publish_paths.app_config, "RUNTIME_RUN_ID", "run123", raising=False)

    assert permission_publish_paths.resolve_run_root_for_run_id("run123") == run_root


def test_copy_permission_bundle_to_latest_creates_latest_copy(monkeypatch, tmp_path: Path):
    source = tmp_path / "runs" / "run123" / "bundles" / "permission_trends"
    source.mkdir(parents=True, exist_ok=True)
    (source / "tables").mkdir(parents=True, exist_ok=True)
    (source / "tables" / "x.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(report_stage.app_config, "DEFAULT_OUTPUT_DIR", str(tmp_path), raising=False)
    monkeypatch.setattr(report_stage.app_config, "ENABLE_PERMISSION_TRENDS_LATEST_MIRROR", True, raising=False)

    latest = report_stage._copy_permission_bundle_to_latest(source)  # pylint: disable=protected-access

    assert latest is not None
    assert latest == tmp_path / "bundles" / "latest" / "permission_trends"
    assert (latest / "tables" / "x.csv").exists()


def test_select_discriminative_permissions_orders_by_rank():
    df = pd.DataFrame(
        {
            "permission": ["p1", "p2", "p3"],
            "cramers_v": [0.10, 0.30, 0.20],
            "mutual_information": [0.2, 0.1, 0.4],
        }
    )

    out = report_stage._select_discriminative_permissions(df, top_k=2)  # pylint: disable=protected-access

    assert out == ["p2", "p3"]


def test_select_dangerous_permissions_for_heatmap_uses_prevalence_order():
    permission_rows = pd.DataFrame(
        {
            "permission_string": ["p1", "p2", "p3"],
            "protection_level": ["dangerous", "DANGEROUS", "normal"],
        }
    )
    prevalence = pd.DataFrame(
        {
            "permission": ["p1", "p2", "p1", "p2"],
            "prevalence": [0.2, 0.9, 0.3, 0.8],
        }
    )

    out = report_stage._select_dangerous_permissions_for_heatmap(  # pylint: disable=protected-access
        permission_rows_df=permission_rows,
        type_prevalence_df=prevalence,
        top_k=2,
    )

    assert out == ["p2", "p1"]


def test_build_permission_trends_layout_check_warns_on_timestamped_png(tmp_path: Path):
    bundle_dir = tmp_path / "permission_trends"
    (bundle_dir / "figures").mkdir(parents=True)
    (bundle_dir / "tables").mkdir(parents=True)
    (bundle_dir / "contracts").mkdir(parents=True)
    (bundle_dir / "docs").mkdir(parents=True)
    (bundle_dir / "figures" / "type_permission_heatmap.latest.png").write_bytes(b"ok")
    (bundle_dir / "figures" / "type_permission_heatmap_20260303T153540Z__90e82c.png").write_bytes(b"old")

    out = report_stage._build_permission_trends_layout_check(bundle_dir=bundle_dir)  # pylint: disable=protected-access

    assert out["status"] == "WARN"
    assert out["timestamped_png_in_latest_count"] == 1


def test_export_permission_trends_bundle_manifest_writes_contract_payload(tmp_path: Path):
    bundle_dir = tmp_path / "permission_trends"
    figures = bundle_dir / "figures"
    tables = bundle_dir / "tables"
    contracts = bundle_dir / "contracts"
    for path in (figures, tables, contracts):
        path.mkdir(parents=True, exist_ok=True)
    fig_path = figures / "family_jsd_heatmap_top12.latest.png"
    tbl_path = tables / "dangerous_distribution_by_type.latest.csv"
    capability_path = tables / "type_capability_bundle_prevalence.latest.csv"
    fig_path.write_bytes(b"png")
    tbl_path.write_text("a,b\n1,2\n", encoding="utf-8")
    capability_path.write_text("a,b\n1,2\n", encoding="utf-8")
    signal_path = tables / "permission_signal_prevalence_by_type.latest.csv"
    signal_behavior_safe_path = tables / "permission_signal_prevalence_by_type_behavior_safe.latest.csv"
    signal_path.write_text("a,b\n1,2\n", encoding="utf-8")
    signal_behavior_safe_path.write_text("a,b\n1,2\n", encoding="utf-8")

    artifact_paths = [
        str(fig_path), str(tbl_path), str(capability_path), str(signal_path),
        str(signal_behavior_safe_path), str(tbl_path),
    ]
    published_paths = perm_bundle_manifest.register_permission_trends_bundle(
        run_id="r1",
        bundle_dir=bundle_dir,
        top_families_visual=12,
        min_visual_family_support=20,
        top_permissions=16,
        artifact_paths=artifact_paths,
    )

    manifest_path = contracts / "permission_trends_bundle_manifest.json"
    inventory_path = contracts / "permission_trends_table_inventory.csv"
    assert published_paths == [*artifact_paths, str(manifest_path), str(inventory_path)]
    assert pd.read_csv(inventory_path).shape[0] == 4
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["bundle_contract_name"] == "permission_trends"
    assert payload["bundle_contract_version"] == "v1"
    assert len(payload["artifacts"]) == 5
    ids = {row["artifact_id"] for row in payload["artifacts"]}
    assert "family_jsd_heatmap_top12" in ids
    assert "dangerous_permission_distribution_by_type" in ids
    assert "type_capability_bundle_prevalence" in ids
    mixed = next(row for row in payload["artifacts"] if row["artifact_id"] == "permission_signal_prevalence_by_type")
    safe = next(
        row for row in payload["artifacts"] if row["artifact_id"] == "permission_signal_prevalence_by_type_behavior_safe"
    )
    assert mixed["interpretation_surface"] == "mixed_signal_secondary"
    assert mixed["preferred_behavior_claim_artifact_id"] == "permission_signal_prevalence_by_type_behavior_safe"
    assert safe["interpretation_surface"] == "behavior_safe_primary"
    assert safe["preferred_behavior_claim_artifact_id"] == "permission_signal_prevalence_by_type_behavior_safe"


def test_build_bundle_metadata_includes_attack_mapping_and_capability_bundle_contract() -> None:
    sample_core_df = pd.DataFrame(
        {
            "sample_id": [1, 2],
            "vt_first_seen_itw_date": ["2025-01-01T00:00:00Z", "2025-03-01T00:00:00Z"],
            "vt_first_submission_at_utc": ["2025-01-01T00:00:00Z", "2025-03-01T00:00:00Z"],
        }
    )
    coverage_df = pd.DataFrame([{"sample_count": 2, "pct_with_permission_rows": 1.0}])
    consensus_df = pd.DataFrame([{"low_vendor_count_flag": 0}, {"low_vendor_count_flag": 1}])
    family_support_df = pd.DataFrame(
        {
            "support_ge_50_flag": [0, 1],
            "support_ge_30_flag": [1, 1],
        }
    )

    out = perm_bundle_metadata.build_bundle_metadata(
        run_id="r1",
        profile_id="android_malware_all_current",
        sample_core_df=sample_core_df,
        coverage_df=coverage_df,
        consensus_df=consensus_df,
        family_support_df=family_support_df,
        selected_vendors=["vendor_a"],
        engine_included_count=5,
        engine_excluded_count=2,
        permission_support_floor=50,
        kept_permission_count=12,
        kept_permissions_by_view={"inclusive": ["a", "b"], "aosp_only": ["a"], "ecosystem": ["a", "b", "c"]},
        analysis_scope="all",
        figure_mode="paper",
        cohort_hash="cohort_hash",
        permission_feature_hash="perm_hash",
        type_heatmap_identity="heatmap_hash",
        dataset_time_contract={},
    )

    policy = out["permission_pattern_policy"]
    assert "capability_bundle_names" in policy
    assert "sms_telephony" in policy["capability_bundle_names"]
    assert int(policy["capability_bundle_rule_count"]) > 0
    assert str(policy["attack_mobile_mapping_version"]).strip()
    assert str(policy["attack_mobile_mapping_hash"]).strip()


def test_export_permission_trends_table_inventory_from_manifest(tmp_path: Path):
    bundle_dir = tmp_path / "permission_trends"
    contracts = bundle_dir / "contracts"
    contracts.mkdir(parents=True, exist_ok=True)
    manifest_path = contracts / "permission_trends_bundle_manifest.json"
    payload = {
        "artifacts": [
            {
                "artifact_id": "dangerous_permission_distribution_by_type",
                "category": "table",
                "filename": "dangerous_distribution_by_type.latest.csv",
                "role": "primary_structural",
                "is_primary": True,
                "used_by": "paper,bundle_only,backfill",
                "keep_in_permission_trends": "yes",
                "target_location": "bundles/permission_trends/tables/csv/primary",
                "needs_latex_export": "yes",
                "interpretation_surface": "not_applicable",
                "preferred_behavior_claim_artifact_id": "",
                "notes": "Primary structural table.",
            }
        ]
    }
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    out = perm_bundle_manifest.export_permission_trends_table_inventory_from_manifest(
        bundle_dir=bundle_dir,
        run_id="r1",
        manifest_path=str(manifest_path),
    )

    out_df = pd.read_csv(Path(out))
    assert out_df.iloc[0]["artifact_id"] == "dangerous_permission_distribution_by_type"
    assert out_df.iloc[0]["needs_latex_export"] == "yes"
    assert out_df.iloc[0]["interpretation_surface"] == "not_applicable"
    assert str(out_df.iloc[0]["preferred_behavior_claim_artifact_id"]) in {"", "nan"}


def test_export_permission_trends_bundle_readme_writes_scope_notes(tmp_path: Path):
    bundle_dir = tmp_path / "permission_trends"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    out = report_stage._export_permission_trends_bundle_readme(  # pylint: disable=protected-access
        run_id="r2",
        bundle_dir=bundle_dir,
    )

    readme = Path(out)
    assert readme.exists()
    text = readme.read_text(encoding="utf-8")
    assert "Permission Trends Bundle" in text
    assert "paper_exports/: strict paper subset" in text


def test_export_jsd_pair_verification_writes_bundle_pair_table(tmp_path: Path):
    jsd_df = pd.DataFrame(
        {
            "run_id": ["r1", "r1", "r1", "r1"],
            "family_canonical": ["a", "b", "a", "b"],
            "other": ["a", "a", "b", "b"],
            "js_distance": [0.0, 0.2, 0.2, 0.0],
        }
    )
    bundle_dir = tmp_path / "permission_trends"
    (bundle_dir / "tables").mkdir(parents=True, exist_ok=True)

    out = report_stage._export_jsd_pair_verification(  # pylint: disable=protected-access
        jsd_df=jsd_df,
        run_id="r1",
        bundle_dir=bundle_dir,
        file_stem="family_jsd_pairs_top12",
    )

    assert out is not None
    pair_path = bundle_dir / "tables" / "family_jsd_pairs_top12.latest.csv"
    assert pair_path.exists()


def test_normalize_analysis_scope_defaults_to_all(monkeypatch):
    monkeypatch.setattr(report_stage.app_config, "ANALYSIS_SCOPE", "bad_value", raising=False)
    out = report_stage._normalize_analysis_scope()  # pylint: disable=protected-access
    assert out == "all"


def test_filter_type_prevalence_for_visuals_excludes_unknown(monkeypatch):
    monkeypatch.setattr(report_stage.app_config, "EXCLUDE_UNKNOWN_TYPE_IN_VISUALS", True, raising=False)
    df = pd.DataFrame(
        {
            "type_slug": ["banker", "unknown"],
            "permission": ["p1", "p1"],
            "prevalence": [0.9, 0.4],
        }
    )
    out = report_stage._filter_type_prevalence_for_visuals(df)  # pylint: disable=protected-access
    assert out["type_slug"].tolist() == ["banker"]


def test_select_visual_families_applies_support_threshold(monkeypatch):
    monkeypatch.setattr(report_stage.app_config, "MIN_FAMILY_SUPPORT_FOR_VISUAL", 3, raising=False)
    monkeypatch.setattr(report_stage.app_config, "MAX_FAMILY_VISUAL_COUNT", 2, raising=False)
    sample_core_df = pd.DataFrame(
        {
            "family_canonical": ["a", "a", "a", "b", "b", "c"],
        }
    )
    out = report_stage._select_visual_families(sample_core_df)  # pylint: disable=protected-access
    assert out == ["a"]


def test_select_visual_families_breaks_ties_deterministically(monkeypatch):
    monkeypatch.setattr(report_stage.app_config, "MIN_FAMILY_SUPPORT_FOR_VISUAL", 2, raising=False)
    monkeypatch.setattr(report_stage.app_config, "MAX_FAMILY_VISUAL_COUNT", 2, raising=False)
    sample_core_df = pd.DataFrame(
        {
            "family_canonical": ["b", "b", "a", "a", "c"],
        }
    )
    out = report_stage._select_visual_families(sample_core_df)  # pylint: disable=protected-access
    assert out == ["a", "b"]


def test_bundle_manifest_canonical_artifact_id_strips_run_stamp_for_signal_tables() -> None:
    path = Path("permission_signal_prevalence_by_type_20260601T164351Z__fe432f.csv")

    artifact_id = perm_bundle_manifest.canonical_bundle_artifact_id_from_path(
        path,
        category="table",
    )
    role, is_primary = perm_bundle_manifest.bundle_artifact_role(artifact_id, "table")
    policy = perm_bundle_manifest.bundle_table_policy(artifact_id)

    assert artifact_id == "permission_signal_prevalence_by_type"
    assert role == "auxiliary_table"
    assert is_primary is False
    assert "should not be the default surface for behavior claims" in policy["notes"]


def test_bundle_manifest_behavior_safe_signal_table_is_primary_structural() -> None:
    path = Path("permission_signal_prevalence_by_type_behavior_safe_20260601T164351Z__fe432f.csv")

    artifact_id = perm_bundle_manifest.canonical_bundle_artifact_id_from_path(
        path,
        category="table",
    )
    role, is_primary = perm_bundle_manifest.bundle_artifact_role(artifact_id, "table")
    policy = perm_bundle_manifest.bundle_table_policy(artifact_id)

    assert artifact_id == "permission_signal_prevalence_by_type_behavior_safe"
    assert role == "primary_structural"
    assert is_primary is True
    assert policy["notes"] == "Primary structural table."


def test_bundle_manifest_signal_evidence_review_is_diagnostic_only() -> None:
    path = Path("permission_signal_evidence_review_20260601T164351Z__fe432f.csv")

    artifact_id = perm_bundle_manifest.canonical_bundle_artifact_id_from_path(
        path,
        category="table",
    )
    role, is_primary = perm_bundle_manifest.bundle_artifact_role(artifact_id, "table")
    policy = perm_bundle_manifest.bundle_table_policy(artifact_id)

    assert artifact_id == "permission_signal_evidence_review"
    assert role == "auxiliary_table"
    assert is_primary is False
    assert perm_bundle_manifest.interpretation_surface(artifact_id) == "evidence_review_only"
    assert policy["used_by"] == "diagnostic_only"
    assert "excluded from model-positive" in policy["notes"]

    androidx_id = perm_bundle_manifest.canonical_bundle_artifact_id_from_path(
        Path(
            "permission_androidx_receiver_evidence_review_"
            "20260601T164351Z__fe432f.csv"
        ),
        category="table",
    )
    androidx_policy = perm_bundle_manifest.bundle_table_policy(androidx_id)
    assert androidx_id == "permission_androidx_receiver_evidence_review"
    assert perm_bundle_manifest.interpretation_surface(androidx_id) == "evidence_review_only"
    assert androidx_policy["used_by"] == "diagnostic_only"


def test_bundle_manifest_temporal_pattern_table_is_primary_structural() -> None:
    path = Path("banker_permission_trend_patterns_20260601T164351Z__fe432f.csv")

    artifact_id = perm_bundle_manifest.canonical_bundle_artifact_id_from_path(
        path,
        category="table",
    )
    role, is_primary = perm_bundle_manifest.bundle_artifact_role(artifact_id, "table")
    policy = perm_bundle_manifest.bundle_table_policy(artifact_id)

    assert artifact_id == "banker_permission_trend_patterns"
    assert role == "primary_structural"
    assert is_primary is True
    assert policy["notes"] == "Primary structural table."


def test_bundle_manifest_signal_tables_publish_behavior_claim_preference_metadata() -> None:
    mixed_id = "family_signal_similarity"
    safe_id = "family_signal_similarity_behavior_safe"

    assert perm_bundle_manifest.interpretation_surface(mixed_id) == "mixed_signal_secondary"
    assert perm_bundle_manifest.preferred_behavior_claim_artifact_id(mixed_id) == safe_id
    assert perm_bundle_manifest.interpretation_surface(safe_id) == "behavior_safe_primary"
    assert perm_bundle_manifest.preferred_behavior_claim_artifact_id(safe_id) == safe_id


def test_bundle_artifact_entry_prefers_behavior_safe_replacement() -> None:
    manifest = {
        "artifacts": [
            {
                "artifact_id": "permission_signal_prevalence_by_type",
                "relative_path": "tables/permission_signal_prevalence_by_type.latest.csv",
                "preferred_behavior_claim_artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
            },
            {
                "artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
                "relative_path": "tables/permission_signal_prevalence_by_type_behavior_safe.latest.csv",
                "preferred_behavior_claim_artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
            },
        ]
    }

    direct = perm_bundle_manifest.bundle_artifact_entry(
        manifest,
        "permission_signal_prevalence_by_type",
        prefer_behavior_claim_surface=False,
    )
    preferred = perm_bundle_manifest.bundle_artifact_entry(
        manifest,
        "permission_signal_prevalence_by_type",
        prefer_behavior_claim_surface=True,
    )

    assert direct is not None
    assert preferred is not None
    assert direct["artifact_id"] == "permission_signal_prevalence_by_type"
    assert preferred["artifact_id"] == "permission_signal_prevalence_by_type_behavior_safe"


def test_resolve_bundle_artifact_path_prefers_behavior_safe_replacement(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "permission_trends"
    tables = bundle_dir / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    mixed_path = tables / "permission_signal_prevalence_by_type.latest.csv"
    safe_path = tables / "permission_signal_prevalence_by_type_behavior_safe.latest.csv"
    mixed_path.write_text("x\n", encoding="utf-8")
    safe_path.write_text("x\n", encoding="utf-8")
    manifest = {
        "artifacts": [
            {
                "artifact_id": "permission_signal_prevalence_by_type",
                "relative_path": "tables/permission_signal_prevalence_by_type.latest.csv",
                "preferred_behavior_claim_artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
            },
            {
                "artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
                "relative_path": "tables/permission_signal_prevalence_by_type_behavior_safe.latest.csv",
                "preferred_behavior_claim_artifact_id": "permission_signal_prevalence_by_type_behavior_safe",
            },
        ]
    }

    direct = perm_bundle_manifest.resolve_bundle_artifact_path(
        bundle_dir=bundle_dir,
        manifest=manifest,
        artifact_id="permission_signal_prevalence_by_type",
        prefer_behavior_claim_surface=False,
    )
    preferred = perm_bundle_manifest.resolve_bundle_artifact_path(
        bundle_dir=bundle_dir,
        manifest=manifest,
        artifact_id="permission_signal_prevalence_by_type",
        prefer_behavior_claim_surface=True,
    )

    assert direct == mixed_path.resolve()
    assert preferred == safe_path.resolve()


def test_consensus_correlation_is_unavailable_with_no_eligible_samples():
    metrics = pd.DataFrame({"sample_id": [1], "permission_entropy": [0.5]})
    consensus = pd.DataFrame(
        {"sample_id": [1], "vendor_count": [0], "consensus_score_all_vendors": [0.5]}
    )
    report, _ = stats.build_consensus_correlation_report(
        pd.DataFrame(), pd.DataFrame(), consensus, "run",
        sample_metrics_df=metrics, spearman_with_bootstrap_ci=lambda *_: pytest.fail("no cohort"),
    )
    assert report.loc[0, "n_samples"] == 0
    assert pd.isna(report.loc[0, "spearman_rho"])


@pytest.mark.parametrize("group", ["banker", "other"])
def test_banker_enrichment_requires_both_groups(group):
    samples = pd.DataFrame({"sample_id": [1], "type_slug": [group]})
    matrix = pd.DataFrame({"sample_id": [1], "example_feature": [1]})
    result = report_stage._build_banker_permission_enrichment(samples, matrix, "run", set())
    assert result.empty


def test_discriminability_uses_only_observed_matrix_rows(monkeypatch):
    samples = pd.DataFrame({
        "sample_id": [1, 2, 3, 4, 5],
        "type_slug": ["a", "b", "a", "b", "a"],
        "permission_status": ["VALID", "VALID_EMPTY", "MISSING", "VALID", "VALID"],
    })
    matrix = pd.DataFrame({"sample_id": [1, 2, 3, 4], "feature": [1, 0, 1, "unavailable"]})
    observed = []
    def record(labels, present):
        observed.append((labels.tolist(), present.tolist()))
        return 1.0, 0.0
    monkeypatch.setattr(stats, "chi2_presence_vs_multiclass", record)
    monkeypatch.setattr(stats, "mutual_information_scores", lambda *_: [0.0])
    result = stats.build_permission_discriminability_rank(samples, matrix, "run")
    assert observed == [(["a", "b"], [1, 0])]
    assert result.loc[0, "global_support"] == 1
    matrix.loc[1, "feature"] = 1
    with pytest.raises(ValueError, match="VALID_EMPTY"):
        stats.build_permission_discriminability_rank(samples, matrix, "run")


def test_discriminability_returns_no_rank_for_unavailable_legacy_matrix():
    samples = pd.DataFrame({"sample_id": [1], "type_slug": ["a"]})
    matrix = pd.DataFrame({"sample_id": [1], "feature": ["unavailable"]})
    assert stats.build_permission_discriminability_rank(samples, matrix, "run").empty
