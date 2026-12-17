"""The deploy tool cannot remove configuration, change access, or move traffic."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY_PATH = Path(__file__).resolve().parent.parent / "deploy" / "deploy.py"
spec = importlib.util.spec_from_file_location("owe_deploy", DEPLOY_PATH)
deploy = importlib.util.module_from_spec(spec)
sys.modules["owe_deploy"] = deploy  # dataclasses look the module up by name
spec.loader.exec_module(deploy)

# The settings the live Cloud Run service holds today, for the ADK engine and Firestore.
TODAY = (
    "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "GCP_PROJECT_ID",
    "FIRESTORE_COLLECTION", "APP_URL", "HOST_OVERRIDE", "GOOGLE_API_KEY",
)  # fmt: skip

# A service that has been given what this Answering Engine needs.
LIVE = deploy.ServiceState(
    exists=True,
    setting_names=(*TODAY, "OWE_CONFIG", "OWE_DATABASE_URL"),
    serving_revisions=("osu-rag-agent-00012-b4j",),
    public=True,
)


def plan(state=LIVE, revision_id="abc1234"):
    return deploy.build_plan(
        gcloud="gcloud", service="osu-rag-agent", region="us-west1",
        project="osu-genesis-hub", revision_id=revision_id, state=state,
    )  # fmt: skip


def test_no_command_sets_or_replaces_configuration_or_access():
    p = plan()
    for command in (p.build, p.deploy, p.promote, p.rollback):
        assert deploy.forbidden_flags(command) == []
        joined = " ".join(command)
        assert "env-vars" not in joined and "secrets" not in joined
        assert "unauthenticated" not in joined and "iam" not in joined


def test_the_new_revision_gets_no_traffic_and_a_tag():
    p = plan()
    assert "--no-traffic" in p.deploy
    assert "--tag=candidate-abc1234" in p.deploy
    assert p.deploy[:4] == ["gcloud", "run", "deploy", "osu-rag-agent"]
    assert f"--image={p.image}" in p.deploy
    assert p.image == (
        "us-west1-docker.pkg.dev/osu-genesis-hub/cloud-run-source-deploy/osu-rag-agent:abc1234"
    )


def test_rollback_targets_the_revision_serving_before_the_deploy():
    p = plan()
    assert p.rollback[-1] == "--to-revisions=osu-rag-agent-00012-b4j=100"
    assert p.promote[-1] == "--to-tags=candidate-abc1234=100"


def test_this_engine_cannot_be_deployed_over_the_live_service_as_it_is_set_up_today():
    # The live service runs the ADK engine against Firestore, which keeps no
    # usage log. Deploying this code there would fail every question.
    today = deploy.ServiceState(
        exists=True, setting_names=TODAY, serving_revisions=LIVE.serving_revisions, public=True
    )
    with pytest.raises(deploy.DeployError, match="OWE_CONFIG, OWE_DATABASE_URL"):
        plan(today)


@pytest.mark.parametrize("missing", ["OWE_CONFIG", "OWE_DATABASE_URL"])
def test_deploy_stops_if_the_live_service_lacks_a_required_setting(missing):
    state = deploy.ServiceState(
        exists=True,
        setting_names=tuple(n for n in LIVE.setting_names if n != missing),
        serving_revisions=LIVE.serving_revisions,
        public=True,
    )
    with pytest.raises(deploy.DeployError, match=missing):
        plan(state)


def test_deploy_stops_if_the_service_does_not_exist():
    with pytest.raises(deploy.DeployError, match="does not exist"):
        plan(deploy.ServiceState(exists=False))


def test_warns_but_does_not_fix_a_service_that_is_not_public():
    state = deploy.ServiceState(
        exists=True, setting_names=LIVE.setting_names,
        serving_revisions=LIVE.serving_revisions, public=False,
    )  # fmt: skip
    assert any("allUsers" in w for w in plan(state).warnings)


def test_forbidden_flags_are_recognised():
    assert deploy.forbidden_flags(["gcloud", "run", "deploy", "--set-env-vars=A=B"]) == [
        "--set-env-vars=A=B"
    ]
    assert deploy.forbidden_flags(["gcloud", "--allow-unauthenticated"]) == [
        "--allow-unauthenticated"
    ]


def test_traffic_tags_are_valid_cloud_run_tags():
    assert deploy.candidate_tag("ABC_1234.x") == "candidate-abc-1234-x"


def test_service_state_is_read_by_name_only():
    calls = []

    def fake_run(command):
        calls.append(list(command))
        joined = " ".join(command)
        if "env[].name" in joined:
            out = "OWE_CONFIG;OWE_DATABASE_URL;GOOGLE_API_KEY\n"
        elif "status.traffic" in joined:
            out = "osu-rag-agent-00012-b4j;osu-rag-agent-00011-f65\t100;0\n"
        else:
            out = "allUsers\n"
        return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")

    state = deploy.read_service_state(
        gcloud="gcloud", service="osu-rag-agent", region="us-west1",
        project="osu-genesis-hub", run=fake_run,
    )  # fmt: skip

    assert state.exists and state.public and state.missing_settings == ()
    assert state.serving_revisions == ("osu-rag-agent-00012-b4j",)
    # No call asks gcloud for a variable's value or for the whole service.
    for call in calls:
        formats = [a for a in call if a.startswith("--format=")]
        assert len(formats) == 1
        assert ".value" not in formats[0] and "valueFrom" not in formats[0]
        assert formats[0] not in ("--format=json", "--format=yaml", "--format=export")


def test_a_missing_service_is_reported_as_missing_not_as_an_error():
    def fake_run(command):
        return subprocess.CompletedProcess(
            command, 1, stdout="", stderr="ERROR: Cannot find service"
        )

    state = deploy.read_service_state(
        gcloud="gcloud", service="x", region="us-west1", project="p", run=fake_run
    )
    assert state.exists is False
