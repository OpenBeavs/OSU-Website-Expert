#!/usr/bin/env python3
"""Deploy the answering engine to Cloud Run without disturbing what is live.

    python answering-engine/deploy/deploy.py                 # show the plan; change nothing
    python answering-engine/deploy/deploy.py --execute       # build, then deploy at 0% traffic

What it does, and why it differs from the script it replaces:

* It never sets, replaces, or reads environment variable values. The service's
  configuration (including GOOGLE_API_KEY) carries over to the new revision
  untouched. The old script passed ``--set-env-vars``, which replaces the whole
  set, so a deploy from a machine without the key in a local ``.env`` removed
  the key from the live service.
* Before doing anything it checks that the live service has every setting the
  engine needs, by name only, and stops if one is missing.
* The new revision receives no traffic. It is reachable only at its own tagged
  URL until someone promotes it. The commands to promote it and to roll back
  are printed, not run.
* Without ``--execute`` it prints the commands and exits.

It never changes IAM. It uses only the Python standard library and the gcloud
CLI you are already signed in to.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLOUDBUILD_CONFIG = "answering-engine/deploy/cloudbuild.yaml"

DEFAULT_SERVICE = "osu-rag-agent"
DEFAULT_REGION = "us-west1"
AGENT_NAME = "osu_website_expert"

# Settings the engine cannot answer without. Checked by name; values are never read.
# The engine needs a configuration file and the PostgreSQL store, which keeps
# the usage log its budget is enforced from. The live Cloud Run service has
# neither: it runs the earlier ADK engine against Firestore, and this check
# stops this code from being deployed over it.
REQUIRED_SETTINGS = ("OWE_CONFIG", "OWE_DATABASE_URL")

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]


class DeployError(RuntimeError):
    """The deploy must not go ahead."""


def gcloud_exe() -> str:
    for name in ("gcloud", "gcloud.cmd"):
        path = shutil.which(name)
        if path:
            return path
    raise DeployError("The gcloud CLI was not found on PATH.")


def run_capture(command: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(list(command), capture_output=True, text=True, encoding="utf-8")


@dataclass
class ServiceState:
    """What the live service looks like. Names and references only, never values."""

    exists: bool
    setting_names: tuple[str, ...] = ()
    serving_revisions: tuple[str, ...] = ()
    public: bool = False

    @property
    def missing_settings(self) -> tuple[str, ...]:
        return tuple(name for name in REQUIRED_SETTINGS if name not in self.setting_names)


def read_service_state(
    *, gcloud: str, service: str, region: str, project: str, run: Runner = run_capture
) -> ServiceState:
    scope = [f"--region={region}", f"--project={project}"]

    # Projecting `.name` means gcloud returns the variable names and nothing else.
    names = run(
        [gcloud, "run", "services", "describe", service, *scope,
         "--format=value(spec.template.spec.containers[0].env[].name)"]
    )  # fmt: skip
    if names.returncode != 0:
        if "Cannot find service" in (names.stderr or "") or "NOT_FOUND" in (names.stderr or ""):
            return ServiceState(exists=False)
        raise DeployError(f"Could not describe {service}: {(names.stderr or '').strip()}")

    traffic = run(
        [gcloud, "run", "services", "describe", service, *scope,
         "--format=value(status.traffic[].revisionName,status.traffic[].percent)"]
    )  # fmt: skip
    revisions: tuple[str, ...] = ()
    if traffic.returncode == 0 and traffic.stdout.strip():
        fields = traffic.stdout.strip().split("\t")
        revision_names = fields[0].split(";")
        percents = fields[1].split(";") if len(fields) > 1 else []
        revisions = tuple(
            name
            for name, percent in zip(revision_names, percents, strict=False)
            if name and percent not in ("", "0", "None")
        )

    policy = run(
        [gcloud, "run", "services", "get-iam-policy", service, *scope,
         "--flatten=bindings[].members", "--filter=bindings.role:roles/run.invoker",
         "--format=value(bindings.members)"]
    )  # fmt: skip
    public = policy.returncode == 0 and "allUsers" in policy.stdout

    return ServiceState(
        exists=True,
        setting_names=tuple(n for n in names.stdout.strip().replace("\n", ";").split(";") if n),
        serving_revisions=revisions,
        public=public,
    )


@dataclass
class Plan:
    image: str
    tag: str
    build: list[str]
    deploy: list[str]
    promote: list[str]
    rollback: list[str] | None
    candidate_card_hint: str
    warnings: list[str] = field(default_factory=list)


def candidate_tag(revision_id: str) -> str:
    """A Cloud Run traffic tag: lowercase letters, digits, and hyphens."""
    cleaned = "".join(c if c.isalnum() else "-" for c in revision_id.lower()).strip("-")
    return f"candidate-{cleaned[:40]}" if cleaned else "candidate"


def build_plan(
    *, gcloud: str, service: str, region: str, project: str, revision_id: str, state: ServiceState
) -> Plan:
    if not state.exists:
        raise DeployError(
            f"Cloud Run service {service!r} does not exist in {project}/{region}. This script "
            "only updates the existing service; creating one (and giving it its settings) is a "
            "separate, deliberate step described in docs/operations.md."
        )
    if state.missing_settings:
        raise DeployError(
            f"The live service is missing required setting(s): {', '.join(state.missing_settings)}. "
            "Nothing was deployed. This Answering Engine answers only with a configuration file "
            "and the PostgreSQL store, so a service still set up for Firestore keeps the revision "
            "it has. This script will not set or replace environment variables."
        )

    tag = candidate_tag(revision_id)
    image = f"{region}-docker.pkg.dev/{project}/cloud-run-source-deploy/{service}:{tag.removeprefix('candidate-')}"
    scope = [f"--region={region}", f"--project={project}"]

    warnings = []
    if not state.public:
        warnings.append(
            "The service does not grant roles/run.invoker to allUsers. OpenBeavs calls it "
            "without credentials, so check its IAM policy. This script does not change IAM."
        )
    if len(state.serving_revisions) != 1:
        warnings.append(
            f"Traffic is currently split across {len(state.serving_revisions)} revisions; "
            "no single rollback target could be chosen."
        )

    return Plan(
        image=image,
        tag=tag,
        build=[
            gcloud,
            "builds",
            "submit",
            f"--project={project}",
            f"--config={CLOUDBUILD_CONFIG}",
            f"--substitutions=_IMAGE={image}",
            ".",
        ],  # fmt: skip
        # No --set-env-vars, --update-env-vars, --set-secrets, or
        # --allow-unauthenticated: settings and IAM carry over unchanged.
        deploy=[
            gcloud,
            "run",
            "deploy",
            service,
            *scope,
            f"--image={image}",
            "--no-traffic",
            f"--tag={tag}",
            "--quiet",
        ],  # fmt: skip
        promote=[
            gcloud,
            "run",
            "services",
            "update-traffic",
            service,
            *scope,
            f"--to-tags={tag}=100",
        ],
        rollback=(
            [
                gcloud,
                "run",
                "services",
                "update-traffic",
                service,
                *scope,
                f"--to-revisions={state.serving_revisions[0]}=100",
            ]
            if len(state.serving_revisions) == 1
            else None
        ),  # fmt: skip
        candidate_card_hint=(
            f"https://{tag}---<service host>/a2a/{AGENT_NAME}/.well-known/agent-card.json"
        ),
        warnings=warnings,
    )


def forbidden_flags(command: Sequence[str]) -> list[str]:
    """Flags that would change live configuration or access. None may appear."""
    banned = (
        "--set-env-vars", "--update-env-vars", "--remove-env-vars", "--clear-env-vars",
        "--set-secrets", "--update-secrets", "--clear-secrets",
        "--allow-unauthenticated", "--no-allow-unauthenticated", "--service-account",
    )  # fmt: skip
    return [arg for arg in command if arg.split("=")[0] in banned]


def git_revision() -> str:
    result = run_capture(["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"])
    if result.returncode != 0 or not result.stdout.strip():
        raise DeployError("Could not read the git revision; pass --revision-id.")
    dirty = run_capture(["git", "-C", str(REPO_ROOT), "status", "--porcelain"]).stdout.strip()
    if dirty:
        raise DeployError(
            "The working tree has uncommitted changes. Commit them first, so the deployed image "
            "matches a commit that can be reviewed and rebuilt."
        )
    return result.stdout.strip()


def show(command: Sequence[str]) -> str:
    return " ".join(f'"{a}"' if " " in a else a for a in command)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--project", help="GCP project ID (default: gcloud's configured project).")
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--service", default=DEFAULT_SERVICE)
    parser.add_argument(
        "--revision-id", help="Label for the image and traffic tag (default: git short SHA)."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Build the image and deploy it at 0%% traffic. Without this, only the plan is shown.",
    )
    args = parser.parse_args(argv)

    try:
        gcloud = gcloud_exe()
        project = args.project
        if not project:
            configured = run_capture([gcloud, "config", "get-value", "project"]).stdout.strip()
            project = configured if configured and configured != "(unset)" else ""
        if not project:
            raise DeployError("No project given and none configured in gcloud; pass --project.")

        revision_id = args.revision_id or git_revision()
        state = read_service_state(
            gcloud=gcloud, service=args.service, region=args.region, project=project
        )
        plan = build_plan(
            gcloud=gcloud, service=args.service, region=args.region, project=project,
            revision_id=revision_id, state=state,
        )  # fmt: skip
        for command in (plan.build, plan.deploy):
            if forbidden_flags(command):
                raise DeployError(
                    f"Refusing to run a command that changes settings: {show(command)}"
                )
    except DeployError as exc:
        print(f"\nDeploy stopped: {exc}\n", file=sys.stderr)
        return 1

    print(f"\nService:            {args.service}  ({project} / {args.region})")
    print(f"Serving now:        {', '.join(state.serving_revisions) or 'unknown'}")
    print(f"Settings present:   {', '.join(state.setting_names)}  (names only; values not read)")
    print(f"New image:          {plan.image}")
    for warning in plan.warnings:
        print(f"WARNING: {warning}")
    print("\n1. Build       " + show(plan.build))
    print("2. Deploy      " + show(plan.deploy) + "      <- receives 0% of traffic")
    print("\nThen, by hand, after checking the candidate:")
    print("   Check       curl " + plan.candidate_card_hint)
    print("   Promote     " + show(plan.promote))
    print(
        "   Roll back   "
        + (show(plan.rollback) if plan.rollback else "(no single serving revision)")
    )

    if not args.execute:
        print(
            "\nPlan only. Nothing was built or deployed. Re-run with --execute to do steps 1 and 2.\n"
        )
        return 0

    for step, command in (("Build", plan.build), ("Deploy", plan.deploy)):
        print(f"\n== {step} ==")
        if subprocess.run(command, cwd=REPO_ROOT).returncode != 0:
            print(f"\n{step} failed. Live traffic was not changed.\n", file=sys.stderr)
            return 1

    print("\nThe new revision is deployed and receives no traffic. Promote or roll back with the")
    print("commands above once the candidate URL has been checked.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
