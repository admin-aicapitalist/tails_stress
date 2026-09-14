import json

from tail_stress.ingest import ingest
from tail_stress.redact import redact_summary

SUMMARY = {
    "run_id": "r1",
    "schema_version": "tail_stress.summary/1",
    "created_utc": "2026-09-14T19:00:00Z",
    "label": "run",
    "target": {
        "model": "google/gemma-4-26b-a4b-it-maas",
        "base_url": "https://aiplatform.googleapis.com/v1beta1/projects/my-proj-123/locations/global/endpoints/openapi",
    },
    "slo": {},
    "levels": [{"index": 0, "metrics": {}, "achieved": {}, "slo": {}, "tokens": {}}],
    "derived": {"max_rate_meeting_slo": {"value": 1.0}, "knee": {"value": None}},
    "provenance": {
        "host": {"hostname": "my-box", "user": "alice"},
        "auth": {"provider": "gcloud", "principal": "alice@example.com"},
        "scenario": {"path": "/home/alice/projects/t/scenarios/x.yaml"},
        "python": {"executable": "/home/alice/.venv/bin/python"},
        "logs": ["/home/alice/results/r1/logs/level-000.log ran on my-box"],
    },
}


def test_project_id_is_replaced():
    out = redact_summary(SUMMARY)
    assert "my-proj-123" not in json.dumps(out)
    assert "/projects/PROJECT/" in out["target"]["base_url"]


def test_hostname_account_and_home_paths_go():
    blob = json.dumps(redact_summary(SUMMARY))
    for secret in ("my-box", "alice@example.com", "/home/alice"):
        assert secret not in blob


def test_identifiers_are_removed_everywhere_they_appear():
    """Hostname leaks into log strings too, not just the field it was read from."""
    out = redact_summary(SUMMARY)
    assert "my-box" not in out["provenance"]["logs"][0]


def test_measurements_are_untouched():
    out = redact_summary(SUMMARY)
    assert out["derived"] == SUMMARY["derived"]
    assert out["levels"] == SUMMARY["levels"]
    assert out["target"]["model"] == SUMMARY["target"]["model"]


def test_redaction_is_marked_and_does_not_mutate_input():
    out = redact_summary(SUMMARY)
    assert out["redacted"] is True
    assert SUMMARY["provenance"]["host"]["hostname"] == "my-box"


def _run_dir(tmp_path):
    d = tmp_path / "run1"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps(SUMMARY))
    return d


def test_ingest_redacts_by_default(tmp_path):
    """ingest means publish, so the safe behaviour is the default one."""
    out = tmp_path / "web"
    ingest([_run_dir(tmp_path)], out)
    assert "my-proj-123" not in (out / "r1.json").read_text()


def test_ingest_can_keep_full_provenance(tmp_path):
    out = tmp_path / "web"
    ingest([_run_dir(tmp_path)], out, redact=False)
    assert "my-proj-123" in (out / "r1.json").read_text()
