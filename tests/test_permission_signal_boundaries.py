from __future__ import annotations

import pandas as pd

from obsidiandroid.pipeline.permission_trends.signal_assignments import assign_permission_signal_keys


def test_vendor_namespaces_do_not_match_inside_other_names() -> None:
    names = [
        ".".join(("com", "anddoes", "launcher", "permission", "UPDATE_COUNT")),
        ".".join(("com", "majeur", "launcher", "permission", "UPDATE_BADGE")),
        ".".join(("me", "everything", "badger", "permission", "TEST")),
        ".".join(("com", "android", "launcher3", "permission", "TEST")),
        ".".join(("com", "google", "android", "launcher", "permission", "TEST")),
        ".".join(("getui", "permission", "getuiservice", "TEST")),
    ]
    all_names = names + ["fixture.example." + name for name in names]
    result = assign_permission_signal_keys(pd.DataFrame({
        "sample_id": range(1, len(all_names) + 1),
        "permission_string": all_names,
        "permission_source": "APP_DEFINED",
    }))
    assert set(result["sample_id"]) == set(range(1, len(names) + 1))
    assert set(result["signal_key"]) == {"launcher_sdk_ecosystem_noise"}


def test_signal_assignment_accepts_missing_permission_source() -> None:
    result = assign_permission_signal_keys(pd.DataFrame({
        "sample_id": [1], "permission_string": ["android.permission.read_sms"]
    }))
    assert set(result["signal_key"]) == {"sms"}
