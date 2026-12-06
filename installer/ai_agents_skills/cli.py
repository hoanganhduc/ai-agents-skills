from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .agents import (
    agent_home_statuses,
    agent_supports_manifest_entry,
    all_agent_names,
    detect_agents,
    target_for,
)
from .antigravity_fixup import antigravity_fixup
from .apply import apply_plan
from .capabilities import looks_like_real_system_root
from .delegation import VERIFIED_FAMILIES, build_external_agent_prechecks
from .delegation_dispatch import dispatch_external_agents
from .delegation_packets import validate_packet_file
from .discovery import candidates_for_platform, current_platform, discover_python_package, discover_tool
from .docs import check_docs_current, generate_docs
from .external_dependencies import (
    apply_external_dependency_plan,
    build_external_dependency_plan,
    verify_external_provision_confirmation,
)
from .lifecycle import rollback as rollback_artifacts
from .lifecycle import uninstall as uninstall_artifacts
from .lifecycle import lifecycle_records, lifecycle_record_schema_issue, load_run_actions
from .lifecycle_matrix import run_lifecycle_matrix
from .library_profiles import SYSTEM_PROFILES, audit_library_profiles
from .manifest import load_manifests, skill_names
from .openclaw_apply import apply_manifest_file as apply_openclaw_manifest_file
from .openclaw_apply import uninstall_manifest as uninstall_openclaw_manifest
from .openclaw_evidence import AGENTS as OPENCLAW_EVIDENCE_AGENTS
from .openclaw_evidence import EVIDENCE_TYPES, INSTALL_MODES, PLATFORMS, SHELLS
from .openclaw_evidence import PATH_STYLES as EVIDENCE_PATH_STYLES
from .openclaw_evidence import build_evidence, load_evidence, native_support_summary
from .openclaw_inventory import DEFAULT_MAX_ENTRIES, EVIDENCE_CLASSES, build_inventory
from .openclaw_manifest import PATH_STYLES, TARGET_AGENTS, approve_manifest, build_manifest, load_inventory, load_manifest
from .openclaw_persistence import check_persistence_manifest_file
from .openclaw_target_apply import (
    apply_target_manifest_file,
    probe_openclaw_target,
    uninstall_target_manifest,
)
from .openclaw_target_evidence import load_target_evidence
from .openclaw_runtime_target_apply import (
    apply_runtime_target_manifest_file,
    broker_state_from_manifest,
    build_runtime_dry_run_manifest,
    build_runtime_probe_evidence,
)
from .openclaw_runtime_target_manifest import (
    approve_runtime_target_manifest,
    load_runtime_target_manifest,
)
from .openclaw_target_manifest import (
    approve_target_manifest,
    build_skill_file_target_manifest,
    load_target_manifest,
)
from .openclaw_target_paths import OPENCLAW_REAL_WRITE_CONFIRMATION_PHRASE
from .planner import (
    CODEWHALE_SCOPE_CONSENT_SKIP_REASON,
    COPILOT_SCOPE_CONSENT_SKIP_REASON,
    SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION,
    SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION,
    SCOPE_CONSENT_SYMLINK_REASONS,
    build_plan,
    openclaw_skill_content_block_reason,
    openclaw_skill_support_block_reason,
    plannable_agents,
    scope_consent_runtime,
    support_file_platform_block_reason,
    support_file_platform_exclusion_declared,
)
from .post_install_smoke import POST_INSTALL_SMOKE_MODES, run_post_install_smoke, smoke_state
from .render import MANAGED_MARKER, SCOPE_CONSENT_SKILL, canonical_skill_dir, canonical_skill_path, render_skill_md
from .runtime import runtime_inventory
from .runtime_smoke import run_installed_runtime_smoke, run_runtime_smoke
from .selectors import (
    artifact_dependency_skills,
    canonical_artifact_name,
    canonical_skill_name,
    resolve_artifacts,
    resolve_skills,
    skill_recommended_templates,
    split_csv,
)
from .skill_python import (
    SkillPythonError,
    SkillPythonUsageError,
    apply_skill_python_plan,
    attested_base_python,
    build_skill_python_plan,
    skill_python_targets,
    skill_venv_path,
    verify_skill_python,
)
from .state import sha256_file
from .state import load_state, preflight_state_path, write_text_atomic
from .target_prechecks import build_target_prechecks
from .verify import verify as verify_state


INSTALL_CONFIRMATION_PHRASE = "I understand the installation and uninstall process"
INSTALL_CONFIRMATION_ENV = "AAS_INSTALL_CONFIRM"
DECLARED_INSTALL_EXCLUSION_CODES = frozenset(
    {
        "antigravity-managed-skill-alias-collision",
        "codewhale-instructions-file-not-loaded",
        "copilot-instructions-file-symlink",
        "platform-inapplicable-support-file",
        SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION,
        SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION,
    }
)
# The rule artifact each scope-consent rule kind is recorded as.
SCOPE_CONSENT_RULE_ARTIFACTS = {
    "json-ask": ("settings-list-merge", "settings-list:{name}"),
    "toml-block": ("settings-compat-merge", "settings-compat:{name}"),
}


def verify_install_confirmation(operation: str) -> None:
    """Validate the install/uninstall confirmation phrase.

    Prefer the non-interactive ``AAS_INSTALL_CONFIRM`` environment variable so
    the confirmation works when stdin is not an interactive terminal (for
    example a backgrounded ``--apply`` run, where reading from stdin would hang
    or read EOF). When the variable is unset, read one line from stdin as before.
    """
    override = os.environ.get(INSTALL_CONFIRMATION_ENV)
    answer = override if override is not None else sys.stdin.readline()
    if not answer:
        raise ValueError(f"{operation} confirmation required before applying changes")
    if answer.strip() != INSTALL_CONFIRMATION_PHRASE:
        raise ValueError(f"{operation} aborted: confirmation phrase did not match")


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    argv = normalize_global_flags(argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}, indent=2))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


def install_root(value: str) -> Path:
    """Resolve a ``--root`` argument to an absolute path.

    The root is not just read: every managed file is recorded against it in
    ``state.json``, and every later command re-reads those records and asks
    whether each artifact still lies within the root it was given.  A relative
    ``--root ./sandbox`` writes relative records, which answer that question
    against whatever directory the next command happens to run from -- so an
    uninstall naming the same directory absolutely finds every record "outside
    selected root", skips all of them, and still reports success.  An unexpanded
    ``--root=~`` misses in the other direction: the appliers expanduser() it and
    write to the real home, while the caller's own real-system checks see the
    literal ``~`` and decide the target is a sandbox.

    ``abspath`` rather than ``resolve``: the root is anchored to a definite
    place, but a symlinked home stays the path the user named, because that is
    the path the agents themselves are configured with.
    """
    return Path(os.path.abspath(os.path.expanduser(value)))


def subcommand_flags_shadowing_a_global(parser: argparse.ArgumentParser) -> dict[str, list[str]]:
    """Return, per subcommand, the option strings the top level already declares.

    A subparser that redeclares a top-level option gets the same destination,
    and argparse resolves the subcommand last: it parses into a fresh namespace
    and copies every name over, so the subparser's default lands on top of the
    value the top level parsed.  The flag then accepts a value, exits zero, and
    reports its own default -- the shape of both the runtime probe's --platform
    and the broker's --agent before they were removed.  ``normalize_global_flags``
    makes the collision unconditional by hoisting those spellings past the
    subcommand, so a shadowed flag is unreachable no matter where it is written.

    Nothing here can repair such a pair; the parser has to not build one, which
    is what the test over this function asserts.
    """
    global_flags = {
        option
        for action in parser._actions
        for option in action.option_strings
    }
    subparsers = [
        action for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    shadowed: dict[str, list[str]] = {}
    for action in subparsers:
        for name, subparser in action.choices.items():
            collisions = sorted(
                option
                for sub_action in subparser._actions
                for option in sub_action.option_strings
                if option in global_flags and option not in {"-h", "--help"}
            )
            if collisions:
                shadowed[name] = collisions
    return shadowed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-agents-skills")
    parser.add_argument("--root", type=install_root, default=Path.home(), help="home root to inspect or manage")
    parser.add_argument("--platform", choices=["linux", "windows", "macos", "wsl"], default=None)
    parser.add_argument("--agent", dest="agents", help="single agent filter")
    parser.add_argument("--agents", help="comma-separated agent filter")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("help")
    sub.add_parser("list-skills")
    sub.add_parser("list-artifacts")
    describe = sub.add_parser("describe")
    describe.add_argument("skill")
    describe_artifact = sub.add_parser("describe-artifact")
    describe_artifact.add_argument("artifact")
    sub.add_parser("generate-docs")
    sub.add_parser("docs-check")

    library_profile_audit = sub.add_parser("library-profile-audit")
    library_profile_audit.add_argument("--profile", help="optional skill profile label for reporting")
    library_profile_audit.add_argument("--system-profile", choices=SYSTEM_PROFILES)
    library_profile_audit.add_argument(
        "--skip-integrity",
        action="store_true",
        help="skip SQLite quick_check for faster read-only candidate discovery",
    )

    runtime_inventory_parser = sub.add_parser("runtime-inventory")
    runtime_inventory_parser.add_argument("--source-root", type=Path, required=True)
    runtime_inventory_parser.add_argument("--max-entries", type=int, default=5000)

    runtime_smoke_parser = sub.add_parser("runtime-smoke")
    runtime_smoke_parser.add_argument("--skill")
    runtime_smoke_parser.add_argument("--skills")
    runtime_smoke_parser.add_argument("--timeout", type=int, default=None)

    installed_runtime_smoke_parser = sub.add_parser("installed-runtime-smoke")
    installed_runtime_smoke_parser.add_argument("--skill")
    installed_runtime_smoke_parser.add_argument("--skills")
    installed_runtime_smoke_parser.add_argument("--timeout", type=int, default=None)
    installed_runtime_smoke_parser.add_argument(
        "--require-complete-coverage",
        action="store_true",
        help="fail unless every runtime skill declared by this revision has managed runtime files",
    )

    installed_runtime_smoke_parser.add_argument("--require-functional", action="store_true",
                                               help="fail on skipped or failed functional cases")
    installed_runtime_smoke_parser.add_argument("--live", action="store_true",
                                               help="run declared read-only live checks with the operator environment")

    delegate_agent = sub.add_parser("delegate-agent")
    delegate_agent.add_argument("--provider", default="auto", help="provider name or auto")
    delegate_agent.add_argument("--providers", help="comma-separated provider list; overrides --provider")
    delegate_agent.add_argument("--task", help="inline task text")
    delegate_agent.add_argument("--task-file", type=Path, help="task file to send over stdin")
    delegate_agent.add_argument("--role", default="research reviewer")
    delegate_agent.add_argument("--template")
    delegate_agent.add_argument("--research", action="store_true")
    delegate_agent.add_argument("--resolved-model")
    delegate_agent.add_argument("--resolved-thinking")
    delegate_agent.add_argument("--max-providers", type=int, default=1)
    delegate_agent.add_argument(
        "--exclude-family",
        action="append",
        default=None,
        choices=sorted(VERIFIED_FAMILIES),
        help=(
            "leave out providers of this model family (repeatable); auto selection then also "
            "leaves out providers whose family is unverified, by the provider table or because "
            "an override or endpoint variable is set for them"
        ),
    )
    delegate_agent.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="per smoke/task timeout in seconds (default: 600)",
    )
    delegate_agent.add_argument("--run-dir", type=Path)
    delegate_agent.add_argument("--dry-run", action="store_true")
    delegate_agent.add_argument("--allow-external-cli", action="store_true")

    validate_delegation_packet = sub.add_parser("validate-delegation-packet")
    validate_delegation_packet.add_argument("--kind", choices=["task", "result"])
    validate_delegation_packet.add_argument("--file", type=Path, required=True)

    openclaw_inventory = sub.add_parser("openclaw-inventory")
    openclaw_inventory.add_argument(
        "--source-root",
        type=Path,
        required=True,
        help="explicit OpenClaw source root to inspect read-only",
    )
    openclaw_inventory.add_argument(
        "--evidence-class",
        choices=EVIDENCE_CLASSES,
        default="fixture-only",
        help="evidence class for the inspected source root; defaults to fixture-only",
    )
    openclaw_inventory.add_argument("--max-entries", type=int, default=DEFAULT_MAX_ENTRIES)

    openclaw_manifest = sub.add_parser("openclaw-dry-run-manifest")
    openclaw_manifest.add_argument(
        "--inventory",
        type=Path,
        required=True,
        help="saved sanitized OpenClaw inventory JSON to convert into a review manifest",
    )
    openclaw_manifest.add_argument(
        "--target-root",
        type=Path,
        required=True,
        help="explicit target home root to inspect read-only for dry-run preconditions",
    )
    openclaw_manifest.add_argument(
        "--target-agents",
        default=",".join(TARGET_AGENTS),
        help="comma-separated target agents; defaults to codex,claude,deepseek,copilot,opencode,antigravity,grok,kimi",
    )
    openclaw_manifest.add_argument("--path-style", choices=PATH_STYLES, default="posix")
    openclaw_manifest.add_argument(
        "--created-at",
        help="optional RFC3339 timestamp for reproducible tests; defaults to current UTC time",
    )

    openclaw_approve = sub.add_parser("openclaw-approve-manifest")
    openclaw_approve.add_argument("--manifest", type=Path, required=True)
    openclaw_approve.add_argument("--reviewer", required=True)
    openclaw_approve.add_argument("--reviewed-at")

    openclaw_apply = sub.add_parser("openclaw-apply-manifest")
    openclaw_apply.add_argument("--manifest", type=Path, required=True)
    openclaw_apply.add_argument("--target-root", type=Path, required=True)
    openclaw_apply.add_argument("--apply", action="store_true")

    openclaw_uninstall = sub.add_parser("openclaw-uninstall-manifest")
    openclaw_uninstall.add_argument("--target-root", type=Path, required=True)
    openclaw_uninstall.add_argument("--manifest-id")
    openclaw_uninstall.add_argument("--apply", action="store_true")

    openclaw_record_evidence = sub.add_parser("openclaw-record-evidence")
    openclaw_record_evidence.add_argument("--evidence-type", choices=EVIDENCE_TYPES, required=True)
    openclaw_record_evidence.add_argument("--evidence-agent", choices=OPENCLAW_EVIDENCE_AGENTS, required=True)
    openclaw_record_evidence.add_argument("--agent-version")
    openclaw_record_evidence.add_argument("--evidence-platform", choices=PLATFORMS, required=True)
    openclaw_record_evidence.add_argument("--install-mode", choices=INSTALL_MODES, required=True)
    openclaw_record_evidence.add_argument("--path-style", choices=EVIDENCE_PATH_STYLES, required=True)
    openclaw_record_evidence.add_argument("--shell", choices=SHELLS, default="none")
    openclaw_record_evidence.add_argument("--observed-behavior", required=True)
    openclaw_record_evidence.add_argument("--limitation", action="append", default=[])
    openclaw_record_evidence.add_argument("--command-summary")
    openclaw_record_evidence.add_argument("--artifact-hash", action="append", default=[])
    openclaw_record_evidence.add_argument("--captured-at")

    openclaw_validate_evidence = sub.add_parser("openclaw-validate-evidence")
    openclaw_validate_evidence.add_argument("--evidence", type=Path, action="append", required=True)

    openclaw_persistence = sub.add_parser("openclaw-persistence-check")
    openclaw_persistence.add_argument("--manifest", type=Path, required=True)

    openclaw_target_probe = sub.add_parser("openclaw-target-probe")
    openclaw_target_probe.add_argument(
        "--openclaw-bin",
        required=True,
        help="absolute owner-controlled OpenClaw executable; PATH lookup is forbidden",
    )
    openclaw_target_probe.add_argument("--skill", help="skill path to include in target-pre-state evidence")
    openclaw_target_probe.add_argument("--include-canary", action="store_true")
    openclaw_target_probe.add_argument(
        "--path-style",
        choices=["posix", "windows-drive", "windows-unc", "wsl-posix", "mounted-windows"],
        default="posix",
    )
    openclaw_target_probe.add_argument("--captured-at")

    openclaw_target_manifest = sub.add_parser("openclaw-target-dry-run-manifest")
    openclaw_target_manifest.add_argument("--skill", required=True)
    openclaw_target_manifest.add_argument(
        "--evidence",
        type=Path,
        action="append",
        required=True,
        help="OpenClaw target evidence JSON file; repeat for each evidence record",
    )
    openclaw_target_manifest.add_argument(
        "--action-class",
        choices=["canary-skill-file", "managed-skill-file"],
        default="managed-skill-file",
    )
    openclaw_target_manifest.add_argument("--created-at")

    openclaw_target_approve = sub.add_parser("openclaw-target-approve-manifest")
    openclaw_target_approve.add_argument("--manifest", type=Path, required=True)
    openclaw_target_approve.add_argument("--reviewer", required=True)
    openclaw_target_approve.add_argument("--reviewed-at")

    openclaw_target_apply = sub.add_parser("openclaw-target-apply-manifest")
    openclaw_target_apply.add_argument("--manifest", type=Path, required=True)
    openclaw_target_apply.add_argument("--apply", action="store_true")
    openclaw_target_apply.add_argument("--real-system", action="store_true")
    openclaw_target_apply.add_argument(
        "--openclaw-bin",
        help="absolute attested OpenClaw executable required for a real-system native post-check",
    )
    openclaw_target_apply.add_argument(
        "--confirm-openclaw-real-write",
        help=f"exact confirmation phrase: {OPENCLAW_REAL_WRITE_CONFIRMATION_PHRASE}",
    )

    openclaw_target_uninstall = sub.add_parser("openclaw-target-uninstall-manifest")
    openclaw_target_uninstall.add_argument("--manifest-id")
    openclaw_target_uninstall.add_argument("--apply", action="store_true")
    openclaw_target_uninstall.add_argument("--real-system", action="store_true")
    openclaw_target_uninstall.add_argument(
        "--confirm-openclaw-real-write",
        help=f"exact confirmation phrase: {OPENCLAW_REAL_WRITE_CONFIRMATION_PHRASE}",
    )

    openclaw_runtime_manifest = sub.add_parser("openclaw-runtime-dry-run-manifest")
    openclaw_runtime_manifest.add_argument("--skill", required=True)
    openclaw_runtime_manifest.add_argument(
        "--evidence", type=Path, action="append", required=True,
        help="OpenClaw runtime target evidence JSON file; repeat for each record",
    )
    openclaw_runtime_manifest.add_argument(
        "--action-class", choices=["managed-support-file", "shared-runtime-file"], default="shared-runtime-file",
    )
    openclaw_runtime_manifest.add_argument("--runtime-root", type=Path, required=True)
    openclaw_runtime_manifest.add_argument("--source-commit", required=True)
    openclaw_runtime_manifest.add_argument("--created-at")

    openclaw_runtime_approve = sub.add_parser("openclaw-runtime-approve-manifest")
    openclaw_runtime_approve.add_argument("--manifest", type=Path, required=True)
    openclaw_runtime_approve.add_argument("--reviewer", required=True)
    openclaw_runtime_approve.add_argument("--reviewed-at")

    openclaw_runtime_apply = sub.add_parser("openclaw-runtime-apply-manifest")
    openclaw_runtime_apply.add_argument("--manifest", type=Path, required=True)
    openclaw_runtime_apply.add_argument("--runtime-root", type=Path, required=True)
    openclaw_runtime_apply.add_argument("--apply", action="store_true")
    openclaw_runtime_apply.add_argument("--real-system", action="store_true")
    openclaw_runtime_apply.add_argument(
        "--confirm-openclaw-real-write",
        help=f"exact confirmation phrase: {OPENCLAW_REAL_WRITE_CONFIRMATION_PHRASE}",
    )

    openclaw_runtime_probe = sub.add_parser("openclaw-runtime-probe")
    openclaw_runtime_probe.add_argument("--skill", required=True)
    openclaw_runtime_probe.add_argument("--runtime-root", type=Path, required=True)
    # --platform is the top-level flag, not a second one declared here.  A
    # subparser that redeclares a global option shares its destination, and
    # argparse copies the subparser's default over whatever the top level
    # parsed, so a locally declared --platform could only ever yield its own
    # default -- there was no way to mint non-linux runtime evidence at all.
    # ``subcommand_flags_shadowing_a_global`` above keeps it that way.
    openclaw_runtime_probe.add_argument("--path-style", default="posix")
    openclaw_runtime_probe.add_argument("--no-live", action="store_true", help="skip live native-loader/quiescence probes")
    openclaw_runtime_probe.add_argument("--out-dir", type=Path, help="write each evidence record to this dir")

    openclaw_broker = sub.add_parser("openclaw-broker")
    openclaw_broker.add_argument("--manifest", type=Path, required=True, help="approved runtime manifest")
    openclaw_broker.add_argument("--runtime-root", type=Path, required=True)
    # --agent is the top-level flag for the same reason as --platform above.
    openclaw_broker.add_argument("--token-file", type=Path, help="per-machine bearer token file (not synced)")
    openclaw_broker.add_argument("--serve", action="store_true", help="bind + serve (host-gated)")
    openclaw_broker.add_argument("--host", default="127.0.0.1")
    openclaw_broker.add_argument("--port", type=int, default=18799)

    doctor = sub.add_parser("doctor")
    add_selection_args(doctor)

    antigravity_fixup_parser = sub.add_parser("antigravity-fixup")
    antigravity_fixup_parser.add_argument("--workspace", help="single workspace directory to trust")
    antigravity_fixup_parser.add_argument("--workspaces", help="comma-separated workspace directories to trust")
    antigravity_fixup_parser.add_argument("--apply", action="store_true")

    provision_external = sub.add_parser("provision-external")
    provision_external.add_argument("--bundles", help="comma-separated allowlisted external dependency bundles")
    provision_external.add_argument("--apply", action="store_true", help="perform the confirmed host-local provision")
    provision_external.add_argument("--real-system", action="store_true")
    provision_external.add_argument(
        "--plan-digest",
        help="exact digest emitted by the preceding dry run; required with --apply",
    )

    provision_skill_python = sub.add_parser("provision-skill-python")
    provision_skill_python.add_argument(
        "--skills",
        action="append",
        help="comma-separated skill names to provision; repeatable (default: every provision=default target)",
    )
    provision_skill_python.add_argument(
        "--include-opt-in", action="store_true", help="also provision the provision=opt-in targets"
    )
    provision_skill_python.add_argument(
        "--venv", help="venv directory (default: AAS_SKILL_VENV, else .agents_skills_venv under --root)"
    )
    provision_skill_python.add_argument(
        "--python", help="base interpreter; must resolve to the attested system Python under /usr/bin"
    )
    provision_skill_python_mode = provision_skill_python.add_mutually_exclusive_group()
    provision_skill_python_mode.add_argument(
        "--recreate", action="store_true", help="remove the identified venv and build it again"
    )
    provision_skill_python_mode.add_argument(
        "--remove", action="store_true", help="remove the identified venv and stop"
    )
    provision_skill_python.add_argument("--apply", action="store_true", help="perform the writes; the default is a dry run")
    provision_skill_python.add_argument("--real-system", action="store_true")

    verify_skill_python_parser = sub.add_parser("verify-skill-python")
    verify_skill_python_parser.add_argument(
        "--venv", help="venv directory (default: AAS_SKILL_VENV, else .agents_skills_venv under --root)"
    )
    verify_skill_python_parser.add_argument(
        "--skills",
        action="append",
        help="comma-separated skill names to probe; repeatable (default: every skill in the receipt)",
    )
    verify_skill_python_parser.add_argument(
        "--include-opt-in", action="store_true", help="probe every manifest target, opt-in ones included"
    )

    precheck = sub.add_parser("precheck")
    add_selection_args(precheck)
    precheck.add_argument("--ignore", help="comma-separated dependency names to ignore")
    precheck.add_argument("--skip", help="comma-separated dependency names to skip for this run")
    precheck.add_argument("--interactive", action="store_true")
    precheck.add_argument("--save-state", action="store_true")
    precheck.add_argument("--real-system", action="store_true")

    audit = sub.add_parser("audit-system")
    add_selection_args(audit)
    add_conflict_args(audit)
    add_install_mode_args(audit)
    audit.add_argument("--migration-report", action="store_true")

    plan = sub.add_parser("plan")
    add_selection_args(plan)
    add_conflict_args(plan)
    add_install_mode_args(plan)

    install = sub.add_parser("install")
    add_selection_args(install)
    add_conflict_args(install)
    add_install_mode_args(install)
    install.add_argument("--dry-run", action="store_true")
    install.add_argument("--apply", action="store_true")
    install.add_argument("--real-system", action="store_true")
    install.add_argument(
        "--require-complete-install",
        action="store_true",
        help="fail before apply when any planned action is skipped, and fail if apply races produce skipped actions",
    )
    install.add_argument(
        "--post-install-smoke",
        choices=POST_INSTALL_SMOKE_MODES,
        default="auto",
        help="post-apply verification mode: auto, verify, strict, or off",
    )
    install.add_argument(
        "--post-install-smoke-timeout",
        type=int,
        default=60,
        help="per-command timeout in seconds for post-install runtime smoke checks",
    )

    verify = sub.add_parser("verify")
    verify.add_argument("--skill")
    verify.add_argument("--skills")

    smoke = sub.add_parser("smoke")
    smoke.add_argument("--skill")
    smoke.add_argument("--skills")

    fake = sub.add_parser("fake-root-lifecycle")
    add_selection_args(fake)
    add_conflict_args(fake)
    add_install_mode_args(fake)
    fake.add_argument(
        "--platform-shape",
        choices=["linux", "macos", "windows", "wsl", "all"],
        default="all",
        help="fake-root shape to exercise; all runs every supported shape",
    )
    fake.add_argument("--keep-fake-roots", action="store_true")

    lifecycle_test = sub.add_parser("lifecycle-test")
    lifecycle_test.add_argument("--matrix", choices=["default", "full", "stress"], default="default")
    lifecycle_test.add_argument("--scenario")
    lifecycle_test.add_argument("--scenarios")
    lifecycle_test.add_argument(
        "--platform-shape",
        choices=["linux", "macos", "windows", "wsl", "all"],
        default="all",
        help="fake-root shape to exercise; all runs every supported shape",
    )
    lifecycle_test.add_argument("--keep-fake-roots", action="store_true")

    rollback = sub.add_parser("rollback")
    rollback.add_argument("--run")
    rollback.add_argument("--all", action="store_true")
    rollback.add_argument("--skill")
    rollback.add_argument("--skills")
    rollback.add_argument("--artifact")
    rollback.add_argument("--artifacts")
    rollback.add_argument("--apply", action="store_true")
    rollback.add_argument("--dry-run", action="store_true")
    rollback.add_argument("--real-system", action="store_true")

    uninstall = sub.add_parser("uninstall")
    uninstall.add_argument("--all", action="store_true")
    uninstall.add_argument("--skill")
    uninstall.add_argument("--skills")
    uninstall.add_argument("--artifact")
    uninstall.add_argument("--artifacts")
    uninstall.add_argument("--apply", action="store_true")
    uninstall.add_argument("--dry-run", action="store_true")
    uninstall.add_argument("--real-system", action="store_true")

    return parser


def add_selection_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--skill")
    parser.add_argument("--skills")
    parser.add_argument("--profile")
    parser.add_argument("--exclude")
    parser.add_argument("--no-skills", action="store_true", help="do not select default skills")
    parser.add_argument("--artifact", help="single artifact in type:name form")
    parser.add_argument("--artifacts", help="comma-separated artifacts in type:name form")
    parser.add_argument("--artifact-profile", help="comma-separated artifact profiles")
    parser.add_argument("--exclude-artifact", help="comma-separated artifacts to exclude")
    parser.add_argument("--with-deps", action="store_true", help="include skills required by selected artifacts")
    parser.add_argument("--with-recommended-templates", action="store_true", dest="with_recommended_templates", help="also install each selected skill's recommended template artifacts")
    parser.add_argument(
        "--runtime-profile",
        choices=["auto", "full", "none"],
        default="auto",
        help="runtime file install profile; auto installs runtime files for selected runtime-backed skills",
    )
    parser.add_argument("--runtime-root", type=Path, help="runtime root for managed runtime files")
    parser.add_argument("--no-runtime", action="store_true", help="do not install runtime files")
    parser.add_argument(
        "--require-all-requested-agents",
        action="store_true",
        help="fail when any explicitly requested --agent or --agents home is unavailable",
    )


def add_conflict_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--adopt", action="store_true")
    parser.add_argument("--backup-replace", action="store_true")
    parser.add_argument("--migrate", action="store_true")


def add_install_mode_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--install-mode",
        choices=["auto", "symlink", "reference", "copy"],
        default="auto",
        help=(
            "skill installation mode; auto is the default and resolves per "
            "agent; explicit modes remain subject to target restrictions. "
            "Symlink uses links where supported, reference writes thin adapters, copy "
            "writes full files"
        ),
    )


def run(args: argparse.Namespace) -> int:
    manifests = load_manifests()
    if args.command == "list-skills":
        return output({"skills": skill_names(manifests)}, args)
    if args.command == "help":
        return output(command_help(), args)
    if args.command == "list-artifacts":
        return output(list_artifacts(manifests), args)
    if args.command == "describe":
        return describe(args, manifests)
    if args.command == "describe-artifact":
        return describe_artifact(args, manifests)
    if args.command == "generate-docs":
        written = generate_docs(manifests)
        return output({"written": [str(path) for path in written]}, args)
    if args.command == "docs-check":
        result = check_docs_current(manifests)
        output(result, args)
        return 0 if result["status"] == "ok" else 1
    if args.command == "library-profile-audit":
        result = audit_library_profiles(
            args.root,
            platform=args.platform,
            system_profile=args.system_profile,
            run_integrity=not args.skip_integrity,
        )
        if args.profile:
            result["selected_skill_profile"] = args.profile
        return output(result, args)
    if args.command == "runtime-inventory":
        return output(runtime_inventory(args.source_root, max_entries=args.max_entries), args)
    if args.command == "runtime-smoke":
        return runtime_smoke(args, manifests)
    if args.command == "installed-runtime-smoke":
        return installed_runtime_smoke(args, manifests)
    if args.command == "delegate-agent":
        return output(dispatch_external_agents(args, manifests), args)
    if args.command == "validate-delegation-packet":
        result = validate_packet_file(args.file, kind=args.kind)
        output(result, args)
        return 0 if result["status"] == "ok" else 1
    if args.command == "openclaw-inventory":
        return output(
            build_inventory(
                args.source_root,
                evidence_class=args.evidence_class,
                max_entries=args.max_entries,
            ),
            args,
        )
    if args.command == "openclaw-dry-run-manifest":
        return output(
            build_manifest(
                load_inventory(args.inventory),
                args.target_root,
                target_agents=split_csv(args.target_agents),
                path_style=args.path_style,
                created_at=args.created_at,
            ),
            args,
        )
    if args.command == "openclaw-approve-manifest":
        return output(
            approve_manifest(
                load_manifest(args.manifest),
                reviewer=args.reviewer,
                reviewed_at=args.reviewed_at,
            ),
            args,
        )
    if args.command == "openclaw-apply-manifest":
        return output(
            apply_openclaw_manifest_file(
                args.manifest,
                args.target_root,
                dry_run=not args.apply,
            ),
            args,
        )
    if args.command == "openclaw-uninstall-manifest":
        return output(
            uninstall_openclaw_manifest(
                args.target_root,
                manifest_id=args.manifest_id,
                dry_run=not args.apply,
            ),
            args,
        )
    if args.command == "openclaw-record-evidence":
        return output(
            build_evidence(
                evidence_type=args.evidence_type,
                agent=args.evidence_agent,
                agent_version=args.agent_version,
                platform=args.evidence_platform,
                install_mode=args.install_mode,
                path_style=args.path_style,
                shell=args.shell,
                observed_behavior=args.observed_behavior,
                limitations=args.limitation,
                command_summary=args.command_summary,
                artifact_hashes=args.artifact_hash,
                captured_at=args.captured_at,
            ),
            args,
        )
    if args.command == "openclaw-validate-evidence":
        evidence_items = [load_evidence(path) for path in args.evidence]
        return output(native_support_summary(evidence_items), args)
    if args.command == "openclaw-persistence-check":
        result = check_persistence_manifest_file(args.manifest)
        output(result, args)
        return 0 if result["status"] == "inert-only" else 1
    if args.command == "openclaw-target-probe":
        return output(
            probe_openclaw_target(
                args.root,
                openclaw_bin=args.openclaw_bin,
                skill=args.skill,
                include_canary=args.include_canary,
                platform=args.platform,
                path_style=args.path_style,
                captured_at=args.captured_at,
            ),
            args,
        )
    if args.command == "openclaw-target-dry-run-manifest":
        skill = canonical_skill_name(args.skill, manifests)
        if skill is None:
            raise ValueError(f"unknown skill: {args.skill}")
        if skill in manifests.get("runtime", {}).get("skills", {}):
            raise ValueError("OpenClaw target real-system manifests do not support runtime-backed skills")
        content_reason = openclaw_skill_content_block_reason(skill)
        if content_reason is not None:
            raise ValueError(content_reason)
        support_reason = openclaw_skill_support_block_reason(skill)
        if support_reason is not None:
            raise ValueError(support_reason)
        spec = manifests["skills"]["skills"][skill]
        content = render_skill_md(skill, spec, "openclaw")
        canonical_source_hash = sha256_file(canonical_skill_path(skill))
        if canonical_source_hash is None:
            raise ValueError(f"canonical OpenClaw skill source is unavailable: {skill}")
        evidence_items = [load_target_evidence(path) for path in args.evidence]
        return output(
            build_skill_file_target_manifest(
                root=args.root,
                skill=skill,
                content=content,
                canonical_source_hash=canonical_source_hash,
                evidence_items=evidence_items,
                action_class=args.action_class,
                created_at=args.created_at,
            ),
            args,
        )
    if args.command == "openclaw-target-approve-manifest":
        return output(
            approve_target_manifest(
                load_target_manifest(args.manifest),
                reviewer=args.reviewer,
                reviewed_at=args.reviewed_at,
            ),
            args,
        )
    if args.command == "openclaw-target-apply-manifest":
        return output(
            apply_target_manifest_file(
                args.manifest,
                args.root,
                dry_run=not args.apply,
                real_system=args.real_system,
                confirm_phrase=args.confirm_openclaw_real_write,
                post_apply_check=is_real_system_root(args.root),
                openclaw_bin=args.openclaw_bin,
            ),
            args,
        )
    if args.command == "openclaw-target-uninstall-manifest":
        return output(
            uninstall_target_manifest(
                args.root,
                manifest_id=args.manifest_id,
                dry_run=not args.apply,
                real_system=args.real_system,
                confirm_phrase=args.confirm_openclaw_real_write,
            ),
            args,
        )
    if args.command == "openclaw-runtime-dry-run-manifest":
        return output(
            build_runtime_dry_run_manifest(
                root=args.root,
                skill=args.skill,
                action_class=args.action_class,
                evidence_paths=args.evidence,
                runtime_root=args.runtime_root,
                source_commit=args.source_commit,
                created_at=args.created_at,
            ),
            args,
        )
    if args.command == "openclaw-runtime-approve-manifest":
        return output(
            approve_runtime_target_manifest(
                load_runtime_target_manifest(args.manifest),
                reviewer=args.reviewer,
                reviewed_at=args.reviewed_at,
            ),
            args,
        )
    if args.command == "openclaw-runtime-probe":
        result = build_runtime_probe_evidence(
            root=args.root,
            skill=args.skill,
            runtime_root=args.runtime_root,
            platform=args.platform or "linux",
            path_style=args.path_style,
            live=not args.no_live,
        )
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)
            written = []
            for ev in result["evidence"]:
                p = args.out_dir / f"evidence-{ev['evidence_type']}.json"
                p.write_text(json.dumps(ev, indent=2), encoding="utf-8")
                written.append(str(p))
            result["written"] = written
        return output(result, args)
    if args.command == "openclaw-runtime-apply-manifest":
        return output(
            apply_runtime_target_manifest_file(
                args.manifest,
                args.root,
                runtime_root=args.runtime_root,
                dry_run=not args.apply,
                real_system=args.real_system,
                confirm_phrase=args.confirm_openclaw_real_write,
            ),
            args,
        )
    if args.command == "openclaw-broker":
        # A token is the broker's only credential: broker_authorize accepts any
        # caller that presents it. A fixed placeholder is therefore a published
        # password, so the no-token-file path gets an unguessable per-process value
        # that is never printed -- the report below still enumerates commands, but
        # nothing can authenticate against it -- and serving demands a real file.
        if args.token_file is not None:
            token = args.token_file.read_text(encoding="utf-8").strip()
            if not token:
                raise ValueError("broker token file is empty")
        elif args.serve:
            raise ValueError("serving the broker requires --token-file (a per-machine bearer token)")
        else:
            token = "unserved-" + secrets.token_urlsafe(32)
        # The broker serves one agent, so a comma-separated filter -- which the
        # shared --agents spelling accepts -- names no agent it could serve.
        broker_agent = args.agents or "main"
        if "," in broker_agent:
            raise ValueError("the broker serves a single agent: --agent takes one name")
        state = broker_state_from_manifest(
            load_runtime_target_manifest(args.manifest),
            runtime_root=args.runtime_root,
            agent=broker_agent,
            token=token,
        )
        if args.serve:  # pragma: no cover - live host only
            from .openclaw_runtime_broker import serve

            serve(state, host=args.host, port=args.port, parent_env=dict(os.environ), run=True)
        return output(
            {
                "status": "ready",
                "runtime_root": str(args.runtime_root),
                "agent": broker_agent,
                "endpoint": f"{args.host}:{args.port}",
                "commands": sorted(f"{s}:{c}" for (s, c) in state.commands),
                "note": "run with --serve to bind (host-gated; bind docker0-gateway + add the managed firewall rule)",
            },
            args,
        )
    if args.command == "doctor":
        return doctor(args, manifests)
    if args.command == "antigravity-fixup":
        return output(
            antigravity_fixup(
                args.root,
                workspace=args.workspace,
                workspaces=args.workspaces,
                apply=args.apply,
            ),
            args,
        )
    if args.command == "provision-external":
        plan = build_external_dependency_plan(
            args.root,
            manifests,
            platform=current_platform(args.platform),
            requested_bundles=split_csv(args.bundles) if args.bundles else None,
        )
        if not args.apply:
            return output({"status": "dry-run", **plan}, args)
        ensure_apply_allowed(args)
        if not args.plan_digest:
            raise ValueError("--plan-digest is required with provision-external --apply")
        verify_external_provision_confirmation(args.plan_digest)
        return output(
            apply_external_dependency_plan(
                plan,
                manifests,
                expected_plan_digest=args.plan_digest,
            ),
            args,
        )
    if args.command == "provision-skill-python":
        return provision_skill_python_command(args, manifests)
    if args.command == "verify-skill-python":
        return verify_skill_python_command(args, manifests)
    if args.command == "precheck":
        return precheck(args, manifests)
    if args.command == "audit-system":
        return audit_system(args, manifests)
    if args.command == "plan":
        plan = make_plan(args, manifests)
        return output(summarize_plan(plan, manifests), args)
    if args.command == "install":
        ensure_apply_allowed(args)
        plan = make_plan(args, manifests)
        if args.require_complete_install:
            require_complete_install_plan(plan, manifests, platform=args.platform)
        confirm_install_process_understood(args, plan)
        result = apply_plan(args.root, plan, dry_run=not args.apply)
        # ``plan`` reports the targets it refuses to serve; applying that same
        # plan did not, and an install that serves none of them still returns
        # an empty action list and a clean status.  Carrying the field through
        # gives a JSON consumer the one fact that distinguishes "nothing to do"
        # from "nothing was done for the target you asked for".
        if plan.get("skipped_agents"):
            result["skipped_agents"] = plan["skipped_agents"]
        exit_code = 0
        if args.require_complete_install:
            incomplete = incomplete_install_actions(
                result.get("actions", []),
                manifests,
                platform=args.platform,
                root=args.root,
            )
            declared_exclusions = declared_install_exclusion_actions(
                result.get("actions", []),
                manifests,
                platform=args.platform,
                root=args.root,
            )
            result["complete_install"] = {
                "status": "failed" if incomplete else "ok",
                "incomplete_action_count": len(incomplete),
                "incomplete_actions": incomplete,
                "declared_exclusion_count": len(declared_exclusions),
                "declared_exclusions": declared_exclusions,
            }
            if incomplete:
                exit_code = 1
        if args.apply:
            selected, _ = resolve_install_selection(args, manifests)
            agents = set(split_csv(args.agents)) if args.agents else None
            result["post_install"] = run_post_install_smoke(
                args.root,
                manifests,
                result,
                skills=set(selected) if selected else None,
                agents=agents,
                platform=args.platform,
                # The same profile the plan was built from, so the runtime smoke
                # asks about the runtimes this install was meant to write.
                runtime_profile="none" if getattr(args, "no_runtime", False) else args.runtime_profile,
                mode=args.post_install_smoke,
                timeout=args.post_install_smoke_timeout,
            )
            if args.post_install_smoke == "strict" and result["post_install"].get("status") != "ok":
                exit_code = 1
        output(result, args)
        return exit_code
    if args.command == "verify":
        return verify(args, manifests)
    if args.command == "smoke":
        return smoke(args, manifests)
    if args.command == "fake-root-lifecycle":
        return fake_root_lifecycle(args, manifests)
    if args.command == "lifecycle-test":
        return lifecycle_test(args, manifests)
    if args.command == "rollback":
        ensure_apply_allowed(args)
        if (
            args.apply
            and not args.all
            and not args.run
            and not args.skill
            and not args.skills
            and not args.artifact
            and not args.artifacts
        ):
            raise ValueError("applied rollback requires --all, --run, --skill, --skills, --artifact, or --artifacts")
        skills = resolve_skill_filter(args, manifests)
        artifacts = resolve_artifact_filter(args, manifests)
        agents = set(split_csv(args.agents)) if args.agents else None
        if args.apply:
            preview = rollback_artifacts(args.root, args.run, skills, agents, artifacts, dry_run=True)
            confirm_lifecycle_process_understood(args, "rollback", preview)
        dry_run = not args.apply
        result = rollback_artifacts(args.root, args.run, skills, agents, artifacts, dry_run=dry_run)
        return output(result, args)
    if args.command == "uninstall":
        ensure_apply_allowed(args)
        if args.apply and not args.all and not args.skill and not args.skills and not args.artifact and not args.artifacts:
            raise ValueError("applied uninstall requires --all, --skill, --skills, --artifact, or --artifacts")
        skills = resolve_skill_filter(args, manifests)
        artifacts = resolve_artifact_filter(args, manifests)
        agents = set(split_csv(args.agents)) if args.agents else None
        dry_run = not args.apply
        if args.apply:
            preview = uninstall_artifacts(args.root, skills, agents, artifacts, dry_run=True)
            confirm_uninstall_process_understood(args, preview)
        result = uninstall_artifacts(args.root, skills, agents, artifacts, dry_run=dry_run)
        return output(result, args)
    raise ValueError(f"unknown command: {args.command}")


def describe(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    canonical = canonical_skill_name(args.skill, manifests)
    if canonical is None:
        raise ValueError(f"unknown skill: {args.skill}")
    return output({"skill": canonical, **manifests["skills"]["skills"][canonical]}, args)


def describe_artifact(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    artifact_type, name = canonical_artifact_name(args.artifact, manifests)
    return output(
        {
            "artifact": f"{artifact_type}:{name}",
            "artifact_type": artifact_type,
            "name": name,
            **manifests["artifacts"]["artifacts"][artifact_type][name],
        },
        args,
    )


def list_artifacts(manifests: dict[str, Any]) -> dict[str, Any]:
    return {
        "artifact_profiles": sorted(manifests["artifacts"]["artifact_profiles"]),
        "artifacts": [
            f"{artifact_type}:{name}"
            for artifact_type, specs in sorted(manifests["artifacts"]["artifacts"].items())
            for name in sorted(specs)
        ],
    }


def skipped_agent_names(
    root: Path,
    requested_agents: list[str] | None,
    agents: list[Any],
    platform: str | None = None,
) -> list[str]:
    """Return the agents an install would not serve, by name.

    Detecting an agent home is a weaker question than being able to install into
    it, so ``detect_agents`` is not enough on its own: ``build_plan`` drops a
    detected target whose managed skill directory it refuses to write through,
    and a target missing from here looks healthy in exactly the commands run to
    find that out.  Such a target stays in the caller's ``detected_agents`` --
    the home really was found -- and appears here as well, which reads as
    "detected, but skipped".
    """
    served = {target.name for target in plannable_agents(root, agents)[0]}
    candidates = requested_agents if requested_agents is not None else all_agent_names()
    return [
        str(status["agent"])
        for status in agent_home_statuses(root, candidates, platform=platform)
        if status["agent"] not in served
    ]


def resolve_agent_targets(args: argparse.Namespace) -> tuple[list[str] | None, list[Any]]:
    requested_agents = split_csv(args.agents) if args.agents else None
    agents = detect_agents(args.root, requested_agents, platform=args.platform)
    if not getattr(args, "require_all_requested_agents", False):
        return requested_agents, agents
    if not requested_agents:
        raise ValueError("--require-all-requested-agents requires --agent or --agents")
    unavailable = [
        status
        for status in agent_home_statuses(args.root, requested_agents, platform=args.platform)
        if not status["eligible"]
    ]
    # Having a home is a weaker condition than being installable into it: a
    # target whose managed skill directory the planner refuses to write through
    # is eligible here and still gets no actions, so requiring every requested
    # target and then not asking the planner's question passes for an install
    # that serves nothing.
    unavailable += [
        skipped for skipped in plannable_agents(args.root, agents)[1]
        if skipped["agent"] in requested_agents
    ]
    if unavailable:
        details = ", ".join(
            f"{status['agent']} ({status['reason']})"
            for status in unavailable
        )
        raise ValueError(f"required agent targets are unavailable: {details}")
    return requested_agents, agents


def doctor(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    platform = current_platform(args.platform)
    selected, selected_artifacts = resolve_install_selection(args, manifests)
    agent_filter, agents = resolve_agent_targets(args)
    detected_agent_names = {agent.name for agent in agents}
    active_skills = [
        skill for skill in selected
        if detected_agent_names
        and any(
            agent_supports_manifest_entry(agent, manifests["skills"]["skills"][skill]["supported_agents"])
            for agent in detected_agent_names
        )
    ]
    required_tools = sorted(required_tools_for(active_skills, manifests))
    tool_results = {
        name: discover_tool(name, manifests["dependencies"]["tools"][name], platform, args.root)
        for name in required_tools
        if name in manifests["dependencies"]["tools"]
    }
    result = {
        "platform": platform,
        "root": str(args.root),
        "selected_skills": selected,
        "selected_artifacts": [f"{kind}:{name}" for kind, name in selected_artifacts],
        "active_skills": active_skills,
        "detected_agents": [agent.name for agent in agents],
        "skipped_agents": skipped_agent_names(args.root, agent_filter, agents, args.platform),
        "tools": tool_results,
    }
    return output(result, args)


def usage_error(args: argparse.Namespace, message: str) -> int:
    """Report a request that cannot be honoured as written and return exit code 2."""
    if getattr(args, "json", False):
        print(json.dumps({"status": "usage-error", "error": message}, indent=2))
    else:
        print(f"usage error: {message}", file=sys.stderr)
    return 2


def skill_python_skill_names(values: list[str] | None) -> set[str] | None:
    """``--skills`` values (repeatable, comma-separated) as a set; ``None`` when absent."""
    names = {name for value in values or [] for name in split_csv(value)}
    return names or None


def provision_skill_python_command(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    venv = skill_venv_path(args.root, args.venv or os.environ.get("AAS_SKILL_VENV"))
    if args.python:
        try:
            attested_base_python(args.python, preflight_ensurepip=False)
        except SkillPythonError as exc:
            return usage_error(args, f"--python {exc}")
    try:
        plan = build_skill_python_plan(
            args.root,
            manifests,
            skills=skill_python_skill_names(args.skills),
            venv=venv,
            python=args.python,
            include_opt_in=args.include_opt_in,
            recreate=args.recreate,
            remove=args.remove,
        )
    except SkillPythonUsageError as exc:
        return usage_error(args, str(exc))
    if not args.apply:
        return output({"status": "dry-run", **plan}, args)
    ensure_apply_allowed(args)
    return output(
        apply_skill_python_plan(plan, log=lambda message: print(message, file=sys.stderr)),
        args,
    )


def verify_skill_python_command(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    venv = skill_venv_path(args.root, args.venv or os.environ.get("AAS_SKILL_VENV"))
    skills = skill_python_skill_names(args.skills)
    targets = None
    if skills is not None or args.include_opt_in:
        try:
            targets = skill_python_targets(manifests, skills=skills, include_opt_in=args.include_opt_in)
        except SkillPythonUsageError as exc:
            return usage_error(args, str(exc))
    attested = attested_base_python(None, preflight_ensurepip=False)
    result = verify_skill_python(venv, targets, attested_python=attested, home=args.root)
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def precheck(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    result = build_precheck_result(args, manifests)
    if getattr(args, "interactive", False) and not args.json:
        interactive_precheck(result)
    if getattr(args, "save_state", False):
        if is_real_system_root(args.root) and not getattr(args, "real_system", False):
            raise ValueError("real-system precheck state writes require --real-system")
        path = args.root / ".ai-agents-skills" / "precheck.json"
        preflight_state_path(args.root, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(result, indent=2, sort_keys=True) + "\n")
        result["state_file"] = str(path)
    return output(result, args)


def build_precheck_result(args: argparse.Namespace, manifests: dict[str, Any]) -> dict[str, Any]:
    platform = current_platform(args.platform)
    selected, selected_artifacts = resolve_install_selection(args, manifests)
    agent_filter, agents = resolve_agent_targets(args)
    detected_agent_names = {agent.name for agent in agents}
    active_skills = [
        skill for skill in selected
        if detected_agent_names
        and any(
            agent_supports_manifest_entry(agent, manifests["skills"]["skills"][skill]["supported_agents"])
            for agent in detected_agent_names
        )
    ]
    ignored = set(split_csv(getattr(args, "ignore", None)))
    skipped = set(split_csv(getattr(args, "skip", None)))
    required = required_dependencies_for(active_skills, manifests) - skipped
    optional = (optional_dependencies_for(active_skills, manifests) - required) - skipped
    results = []
    python_command: str | None = None

    ordered_required = sorted(required, key=lambda item: (item != "python-runtime", item))
    ordered_optional = sorted(optional, key=lambda item: (item != "python-runtime", item))
    for name in ordered_required:
        result = discover_dependency(name, True, manifests, platform, python_command, args.root)
        result.update(dependency_context(name, active_skills, manifests))
        if name == "python-runtime" and result.get("command"):
            python_command = result["command"]
        results.append(result)
    for name in ordered_optional:
        result = discover_dependency(name, False, manifests, platform, python_command, args.root)
        result.update(dependency_context(name, active_skills, manifests))
        if name == "python-runtime" and result.get("command"):
            python_command = result["command"]
        results.append(result)
    target_prechecks = build_target_prechecks(args.root, platform, agent_filter, agents)
    external_agent_prechecks = build_external_agent_prechecks(
        args.root,
        platform,
        manifests["delegation"],
    )

    actionable = [item for item in results if item["dependency"] not in ignored]
    missing_required = [
        item for item in actionable
        if item["required"] and item["status"] in {"missing", "unknown"}
    ]
    degraded_required = [
        item for item in actionable
        if item["required"] and item["status"] == "degraded"
    ]
    status = "ok"
    if not agents:
        status = "no-agent-homes"
    elif missing_required:
        status = "missing-required"
    elif degraded_required:
        status = "degraded"
    return {
        "status": status,
        "platform": platform,
        "root": str(args.root),
        "selected_skills": selected,
        "selected_artifacts": [f"{kind}:{name}" for kind, name in selected_artifacts],
        "active_skills": active_skills,
        "detected_agents": [agent.name for agent in agents],
        "skipped_agents": skipped_agent_names(args.root, agent_filter, agents, args.platform),
        "ignored_dependencies": sorted(ignored),
        "skipped_dependencies": sorted(skipped),
        "dependencies": results,
        "target_prechecks": target_prechecks,
        "external_agent_prechecks": external_agent_prechecks,
        "missing_required": missing_required,
        "missing_optional": [
            item for item in actionable
            if not item["required"] and item["status"] in {"missing", "unknown"}
        ],
        "resume_hint": "install missing software, then rerun precheck; use --ignore or --skip for accepted gaps",
    }


def make_plan(args: argparse.Namespace, manifests: dict[str, Any]) -> dict[str, Any]:
    selected, selected_artifacts = resolve_install_selection(args, manifests)
    agent_filter, agents = resolve_agent_targets(args)
    runtime_profile = "none" if getattr(args, "no_runtime", False) else args.runtime_profile
    return build_plan(
        args.root,
        manifests,
        selected,
        agents,
        args.adopt,
        args.backup_replace,
        args.migrate,
        selected_artifacts,
        args.install_mode,
        runtime_profile,
        args.runtime_root,
        args.platform,
        requested_agents=agent_filter,
    )


def incomplete_install_actions(
    actions: list[dict[str, Any]],
    manifests: dict[str, Any] | None = None,
    *,
    platform: str | None = None,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    """Return actions that would leave a requested install surface unresolved."""
    return [
        {
            "agent": action.get("agent"),
            "skill": action.get("skill"),
            "artifact_id": action.get("artifact_id"),
            "path": action_target_path(action),
            "classification": action.get("classification"),
            "operation": action.get("operation"),
            "reason": action.get("reason"),
        }
        for action in actions
        if action.get("operation") in {"skip", "skip-conflict"}
        and not declared_install_exclusion(
            action,
            manifests,
            platform=platform,
            root=root,
        )
    ]


def declared_install_exclusion(
    action: dict[str, Any],
    manifests: dict[str, Any] | None = None,
    *,
    platform: str | None = None,
    root: Path | None = None,
) -> bool:
    if (
        action.get("operation") != "skip"
        or action.get("classification") != "blocked"
        or action.get("declared_exclusion") is not True
        or action.get("exclusion_code") not in DECLARED_INSTALL_EXCLUSION_CODES
    ):
        return False
    code = action["exclusion_code"]
    if code == "antigravity-managed-skill-alias-collision":
        name = action.get("artifact_name")
        structurally_valid = (
            action.get("agent") == "antigravity"
            and action.get("artifact_type") == "entrypoint-alias"
            and isinstance(name, str)
            and bool(name)
            and action.get("skill") == name
            and action.get("artifact_id") == f"entrypoint-alias:{name}"
            and action.get("reason")
            == "Antigravity global skill alias name conflicts with a managed skill file"
        )
        if not structurally_valid or manifests is None or root is None:
            return False
        skill_specs = manifests.get("skills", {}).get("skills", {})
        alias_specs = (
            manifests.get("artifacts", {})
            .get("artifacts", {})
            .get("entrypoint-alias", {})
        )
        alias_spec = alias_specs.get(name) if isinstance(alias_specs, dict) else None
        if not (
            name in skill_specs
            and isinstance(alias_spec, dict)
            and "antigravity" in alias_spec.get("supported_agents", [])
        ):
            return False
        expected_path = target_for(root, "antigravity").target_dir_for(
            "entrypoint-alias"
        ) / f"{name}.md"
        return install_target_paths_match(action_target_path(action), expected_path)
    if code == "codewhale-instructions-file-not-loaded":
        return scope_consent_block_exclusion_valid(
            action, "codewhale", CODEWHALE_SCOPE_CONSENT_SKIP_REASON, root
        )
    if code == "copilot-instructions-file-symlink":
        return scope_consent_block_exclusion_valid(
            action, "copilot", COPILOT_SCOPE_CONSENT_SKIP_REASON, root
        )
    if code in {SCOPE_CONSENT_RULES_SYMLINK_EXCLUSION, SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION}:
        return scope_consent_rule_exclusion_valid(action, code, root)
    if code != "platform-inapplicable-support-file":
        return False
    skill = action.get("skill")
    source_path = action.get("source_path")
    if (
        action.get("artifact_type") != "skill-support-file"
        or not isinstance(skill, str)
        or not skill
        or not isinstance(source_path, str)
        or not source_path
    ):
        return False
    source = Path(source_path)
    try:
        skill_root = canonical_skill_dir(skill).resolve(strict=True)
        relative = source.resolve(strict=True).relative_to(skill_root)
    except (OSError, RuntimeError, ValueError):
        return False
    expected_reason = support_file_platform_block_reason(relative, platform)
    if expected_reason is None or action.get("reason") != expected_reason:
        return False
    if manifests is None or root is None:
        return False
    skill_spec = manifests.get("skills", {}).get("skills", {}).get(skill)
    agent_name = action.get("agent")
    if (
        not isinstance(skill_spec, dict)
        or not isinstance(agent_name, str)
        or not agent_supports_manifest_entry(
            agent_name,
            skill_spec.get("supported_agents", []),
        )
    ):
        return False
    if not support_file_platform_exclusion_declared(
        manifests,
        skill,
        relative,
        platform,
    ):
        return False
    try:
        expected_path = target_for(root, agent_name).support_dir_for(skill) / relative
    except ValueError:
        return False
    return install_target_paths_match(action_target_path(action), expected_path)


def scope_consent_block_exclusion_valid(
    action: dict[str, Any],
    agent: str,
    reason: str,
    root: Path | None,
) -> bool:
    """Say whether ``action`` is the scope-consent block exclusion planned for ``agent``."""
    if root is None:
        return False
    return (
        action.get("agent") == agent
        and action.get("artifact_type") == "instruction-block"
        and action.get("skill") == SCOPE_CONSENT_SKILL
        and action.get("reason") == reason
        and install_target_paths_match(
            action_target_path(action),
            target_for(root, agent).instructions_file,
        )
    )


def scope_consent_rule_exclusion_valid(
    action: dict[str, Any],
    code: str,
    root: Path | None,
) -> bool:
    """Say whether ``action`` is a scope-consent rule action skipped as ``code`` plans it.

    The agent must be one the installer writes rules for; the skill, artifact
    type, artifact id and path must be that agent's rule target; and the reason
    must be the symlink reason of that kind of target, or, for a user table,
    one of the runtime's reasons for that agent.
    """
    if root is None:
        return False
    runtime = scope_consent_runtime()
    agent = action.get("agent")
    if agent not in runtime.RULE_AGENTS:
        return False
    target = runtime.rule_target(agent, root)
    expected = SCOPE_CONSENT_RULE_ARTIFACTS.get(target["kind"])
    if expected is None:
        return False
    artifact_type, artifact_id = expected
    name = ".".join(target["json_path"]) if target["kind"] == "json-ask" else target["managed_id"]
    if code == SCOPE_CONSENT_RULES_USER_TABLE_EXCLUSION:
        reasons = runtime.USER_TABLE_REASONS.get(agent, frozenset())
    else:
        reasons = frozenset({SCOPE_CONSENT_SYMLINK_REASONS[target["kind"]]})
    return (
        action.get("skill") == SCOPE_CONSENT_SKILL
        and action.get("artifact_type") == artifact_type
        and action.get("artifact_id") == artifact_id.format(name=name)
        and action.get("reason") in reasons
        and install_target_paths_match(action_target_path(action), Path(target["path"]))
    )


def action_target_path(action: dict[str, Any]) -> Any:
    """Return the target of a planned action or of its applied result.

    A plan names the target ``path``; ``apply_plan`` records the same target as
    ``artifact``.  The complete-install gate reads both, before and after apply.
    """
    path = action.get("path")
    return path if path else action.get("artifact")


def install_target_paths_match(actual: Any, expected: Path) -> bool:
    if not isinstance(actual, str) or not actual:
        return False
    return os.path.normcase(os.path.abspath(actual)) == os.path.normcase(
        os.path.abspath(str(expected))
    )


def declared_install_exclusion_actions(
    actions: list[dict[str, Any]],
    manifests: dict[str, Any] | None = None,
    *,
    platform: str | None = None,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    return [
        {
            "agent": action.get("agent"),
            "skill": action.get("skill"),
            "artifact_id": action.get("artifact_id"),
            "artifact_type": action.get("artifact_type"),
            "exclusion_code": action.get("exclusion_code"),
            "reason": action.get("reason"),
        }
        for action in actions
        if declared_install_exclusion(
            action,
            manifests,
            platform=platform,
            root=root,
        )
    ]


def require_complete_install_plan(
    plan: dict[str, Any],
    manifests: dict[str, Any] | None = None,
    *,
    platform: str | None = None,
) -> None:
    skipped_agents = plan.get("skipped_agents", [])
    incomplete = incomplete_install_actions(
        plan.get("actions", []),
        manifests,
        platform=platform or plan.get("platform"),
        root=Path(plan["root"]) if isinstance(plan.get("root"), str) else None,
    )
    if not skipped_agents and not incomplete:
        return
    details: list[str] = []
    if skipped_agents:
        details.append(f"{len(skipped_agents)} requested agent target(s) skipped")
    if incomplete:
        details.append(f"{len(incomplete)} install action(s) unresolved")
    raise ValueError("complete install requirement failed: " + "; ".join(details))


def audit_system(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    platform = current_platform(args.platform)
    selected, selected_artifacts = resolve_install_selection(args, manifests)
    agent_filter, agents = resolve_agent_targets(args)
    precheck_result = build_precheck_result(args, manifests)
    runtime_profile = "none" if getattr(args, "no_runtime", False) else args.runtime_profile
    default_plan = build_plan(
        args.root,
        manifests,
        selected,
        agents,
        artifacts=selected_artifacts,
        install_mode=args.install_mode,
        runtime_profile=runtime_profile,
        runtime_root=args.runtime_root,
        platform=args.platform,
        requested_agents=agent_filter,
    )
    requested_plan = build_plan(
        args.root,
        manifests,
        selected,
        agents,
        args.adopt,
        args.backup_replace,
        args.migrate,
        selected_artifacts,
        args.install_mode,
        runtime_profile,
        args.runtime_root,
        args.platform,
        requested_agents=agent_filter,
    )
    adopt_plan = build_plan(
        args.root,
        manifests,
        selected,
        agents,
        adopt=True,
        artifacts=selected_artifacts,
        install_mode=args.install_mode,
        runtime_profile=runtime_profile,
        runtime_root=args.runtime_root,
        platform=args.platform,
        requested_agents=agent_filter,
    )
    migrate_plan = build_plan(
        args.root,
        manifests,
        selected,
        agents,
        migrate=True,
        artifacts=selected_artifacts,
        install_mode=args.install_mode,
        runtime_profile=runtime_profile,
        runtime_root=args.runtime_root,
        platform=args.platform,
        requested_agents=agent_filter,
    )
    adopt_migrate_plan = build_plan(
        args.root,
        manifests,
        selected,
        agents,
        adopt=True,
        migrate=True,
        artifacts=selected_artifacts,
        install_mode=args.install_mode,
        runtime_profile=runtime_profile,
        runtime_root=args.runtime_root,
        platform=args.platform,
        requested_agents=agent_filter,
    )
    state = load_state(args.root)
    result = {
        "status": audit_status(default_plan, precheck_result, state),
        "platform": platform,
        "root": str(args.root),
        "selected_skills": selected,
        "selected_artifacts": [f"{kind}:{name}" for kind, name in selected_artifacts],
        "detected_agents": [agent.name for agent in agents],
        "skipped_agents": skipped_agent_names(args.root, agent_filter, agents, args.platform),
        "managed_state": {
            "artifact_count": len(state.get("artifacts", [])),
            "run_count": len(state.get("runs", [])),
        },
        "instruction_files": [instruction_file_status(agent.instructions_file, agent.name) for agent in agents],
        "skill_coverage": [skill_coverage(agent, manifests, state) for agent in agents],
        "plan_summaries": {
            "default": plan_counts(default_plan),
            "requested": plan_counts(requested_plan),
            "adopt": plan_counts(adopt_plan),
            "migrate": plan_counts(migrate_plan),
            "adopt_and_migrate": plan_counts(adopt_migrate_plan),
        },
        "missing_by_agent": missing_by_agent(default_plan),
        "dependency_summary": {
            "status": precheck_result["status"],
            "missing_required": [item["dependency"] for item in precheck_result["missing_required"]],
            "degraded_required": [
                item["dependency"]
                for item in precheck_result["dependencies"]
                if item.get("required") and item.get("status") == "degraded"
            ],
            "missing_optional": [item["dependency"] for item in precheck_result["missing_optional"]],
            "manual": [
                item["dependency"]
                for item in precheck_result["dependencies"]
                if item.get("status") == "manual"
            ],
        },
        "external_agent_prechecks": precheck_result["external_agent_prechecks"],
        "recommendations": audit_recommendations(default_plan, precheck_result, state),
    }
    if getattr(args, "migration_report", False):
        result["migration_report"] = migration_report(result, args)
    return output(result, args)


def audit_status(plan: dict[str, Any], precheck_result: dict[str, Any], state: dict[str, Any]) -> str:
    if not state.get("artifacts"):
        return "not-managed"
    if precheck_result["status"] in {"missing-required", "degraded"}:
        return "attention-required"
    counts = plan_counts(plan)
    operations = counts["operations"]
    if any(
        operations.get(operation)
        for operation in (
            "create",
            "upsert",
            "update",
            "merge",
            "adopt",
            "backup-replace",
            "migrate-install",
            "skip",
            "skip-conflict",
        )
    ):
        return "drift-detected"
    return "ok"


def instruction_file_status(path: Path, agent: str) -> dict[str, Any]:
    if not path.exists():
        return {"agent": agent, "path": str(path), "exists": False, "managed_marker_count": 0, "size": 0}
    text = path.read_text(encoding="utf-8", errors="replace")
    return {
        "agent": agent,
        "path": str(path),
        "exists": True,
        "managed_marker_count": text.count("<!-- ai-agents-skills:"),
        "has_repo_management_notice": "ai-agents-skills:repo-management:start" in text,
        "size": len(text.encode("utf-8")),
    }


def skill_coverage(agent: Any, manifests: dict[str, Any], state: dict[str, Any] | None = None) -> dict[str, Any]:
    canonical = set(manifests["skills"]["skills"])
    aliases = manifests["skills"].get("legacy_aliases", {})
    alias_to_canonical = {
        alias: skill
        for skill, skill_aliases in aliases.items()
        for alias in skill_aliases
    }
    skill_paths = skill_paths_for_agent(agent)
    names = set(skill_paths)
    legacy_present = {
        alias_to_canonical[name]: name
        for name in names
        if name in alias_to_canonical
    }
    state = state or {"artifacts": []}
    state_managed = {
        item.get("skill")
        for item in state.get("artifacts", [])
        if item.get("agent") == agent.name
        and item.get("artifact_type") == "skill-file"
        and item.get("managed")
    }
    managed = []
    unmanaged = []
    for name in sorted(names & canonical):
        path = skill_paths[name]
        if skill_is_managed(name, path, state_managed):
            managed.append(name)
        else:
            unmanaged.append(name)
    return {
        "agent": agent.name,
        "skills_dir": str(agent.skills_dir),
        "canonical_present": sorted(names & canonical),
        "canonical_missing": sorted(canonical - names),
        "managed_canonical": managed,
        "unmanaged_canonical": unmanaged,
        "legacy_aliases_present": legacy_present,
        "extra_local": sorted(names - canonical - set(alias_to_canonical)),
    }


def skill_paths_for_agent(agent: Any) -> dict[str, Path]:
    if not agent.skills_dir.exists():
        return {}
    if getattr(agent, "skill_file_layout", "") == "flat-md":
        return {
            path.stem: path
            for path in agent.skills_dir.glob("*.md")
            if path.is_file()
        }
    return {
        path.parent.name: path
        for path in agent.skills_dir.glob("*/SKILL.md")
        if path.is_file()
    }


def skill_is_managed(skill: str, path: Path, state_managed: set[str | None]) -> bool:
    if skill in state_managed:
        return True
    source_path = canonical_skill_path(skill)
    if path.is_symlink() and source_path.exists() and path.resolve() == source_path.resolve():
        return True
    text = path.read_text(encoding="utf-8", errors="replace")
    return MANAGED_MARKER in text


def plan_counts(plan: dict[str, Any]) -> dict[str, Any]:
    operations = Counter(action["operation"] for action in plan["actions"])
    classifications = Counter(action.get("classification") for action in plan["actions"])
    artifact_types = Counter(action.get("artifact_type") for action in plan["actions"])
    return {
        "action_count": len(plan["actions"]),
        "operations": dict(sorted(operations.items())),
        "classifications": dict(sorted(classifications.items(), key=lambda item: str(item[0]))),
        "artifact_types": dict(sorted(artifact_types.items(), key=lambda item: str(item[0]))),
    }


def missing_by_agent(plan: dict[str, Any]) -> dict[str, list[str]]:
    missing: dict[str, set[str]] = defaultdict(set)
    for action in plan["actions"]:
        if action.get("operation") in {"create", "upsert"}:
            missing[action["agent"]].add(action.get("skill", action.get("artifact_name", "")))
    return {agent: sorted(skills) for agent, skills in sorted(missing.items())}


def audit_recommendations(
    plan: dict[str, Any],
    precheck_result: dict[str, Any],
    state: dict[str, Any],
) -> list[str]:
    recommendations = []
    counts = plan_counts(plan)
    if not state.get("artifacts"):
        recommendations.append("No managed artifacts are recorded; install or adopt selected artifacts before relying on verify.")
    if counts["classifications"].get("legacy"):
        recommendations.append("Run a reviewed --migrate dry-run for legacy aliases before canonicalizing names.")
    if counts["classifications"].get("unmanaged"):
        recommendations.append("Review unmanaged canonical files and choose --adopt or --backup-replace per skill.")
    if precheck_result["status"] == "degraded":
        recommendations.append("Run native-substrate checks for degraded Windows executables before treating them as fully verified.")
    if precheck_result["missing_required"]:
        recommendations.append("Install or explicitly skip/ignore missing required dependencies before installing affected skills.")
    return recommendations


def migration_report(audit: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    scope = selected_scope_args(args)
    agents = []
    for coverage in audit.get("skill_coverage", []):
        agent = coverage["agent"]
        canonical_unmanaged = coverage.get("unmanaged_canonical", [])
        legacy_aliases = coverage.get("legacy_aliases_present", {})
        missing = coverage.get("canonical_missing", [])
        extra_local = coverage.get("extra_local", [])
        commands = []
        if legacy_aliases:
            commands.append(f"plan {scope} --agent {agent} --migrate".strip())
        if canonical_unmanaged:
            commands.append(f"plan {scope} --agent {agent} --adopt".strip())
        if missing:
            commands.append(f"plan {scope} --agent {agent}".strip())
        agents.append(
            {
                "agent": agent,
                "managed": coverage.get("managed_canonical", []),
                "canonical_unmanaged": canonical_unmanaged,
                "legacy_aliases": legacy_aliases,
                "missing": missing,
                "extra_local": extra_local,
                "recommended_dry_runs": commands,
            }
        )
    return {
        "summary": "Review these dry-run commands before any adopt, migrate, or replace operation.",
        "agents": agents,
        "blocked_artifacts": "see audit plan summaries and run plan --json for per-artifact blocking reasons",
    }


def selected_scope_args(args: argparse.Namespace) -> str:
    parts = []
    if getattr(args, "skill", None):
        parts.append(f"--skill {args.skill}")
    if getattr(args, "skills", None):
        parts.append(f"--skills {args.skills}")
    if getattr(args, "profile", None):
        parts.append(f"--profile {args.profile}")
    if getattr(args, "no_skills", False):
        parts.append("--no-skills")
    if getattr(args, "artifact", None):
        parts.append(f"--artifact {args.artifact}")
    if getattr(args, "artifacts", None):
        parts.append(f"--artifacts {args.artifacts}")
    if getattr(args, "artifact_profile", None):
        parts.append(f"--artifact-profile {args.artifact_profile}")
    if getattr(args, "require_all_requested_agents", False):
        parts.append("--require-all-requested-agents")
    return " ".join(parts) or "--profile research-core"


def resolve_install_selection(
    args: argparse.Namespace,
    manifests: dict[str, Any],
) -> tuple[list[str], list[tuple[str, str]]]:
    selected_artifacts = resolve_artifacts(args, manifests)
    selected_skills = set(resolve_skills(args, manifests))
    if getattr(args, "with_deps", False):
        selected_skills.update(artifact_dependency_skills(selected_artifacts, manifests))
    if getattr(args, "with_recommended_templates", False):
        selected_artifacts = sorted(
            set(selected_artifacts) | skill_recommended_templates(selected_skills, manifests)
        )
    return sorted(selected_skills), selected_artifacts


def summarize_plan(
    plan: dict[str, Any],
    manifests: dict[str, Any] | None = None,
) -> dict[str, Any]:
    declared_exclusions = declared_install_exclusion_actions(
        plan["actions"],
        manifests,
        platform=plan.get("platform"),
        root=Path(plan["root"]) if isinstance(plan.get("root"), str) else None,
    )
    return {
        "root": plan["root"],
        "action_count": len(plan["actions"]),
        "declared_exclusion_count": len(declared_exclusions),
        "declared_exclusions": declared_exclusions,
        "actions": [
            {
                key: action.get(key)
                for key in (
                    "kind",
                    "agent",
                    "skill",
                    "artifact_id",
                    "artifact_name",
                    "path",
                    "legacy_path",
                    "source_path",
                    "classification",
                    "operation",
                    "install_mode",
                    "mode_reason",
                    "capability_evidence",
                    "fallback_mode",
                    "reason",
                    "artifact_type",
                    "owner",
                    "source_relpath",
                    "target_relpath",
                    "source_sha256",
                    "canonical_source_sha256",
                    "mode",
                    "newline_policy",
                    "file_type",
                    "runtime_root",
                    "declared_exclusion",
                    "exclusion_code",
                )
            }
            for action in plan["actions"]
        ],
        "skipped_agents": plan["skipped_agents"],
    }


def verify(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    skills = resolve_skill_filter(args, manifests)
    agents = set(split_csv(args.agents)) if args.agents else None
    result = verify_state(args.root, skills, agents)
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def smoke(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    skills = resolve_skill_filter(args, manifests)
    agents = set(split_csv(args.agents)) if args.agents else None
    result = smoke_state(args.root, skills, agents)
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def fake_root_lifecycle(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    result = run_lifecycle_matrix(
        manifests,
        matrix="custom",
        platform_shape=args.platform_shape,
        agents=args.agents,
        keep_fake_roots=args.keep_fake_roots,
        custom_args=args,
    )
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def lifecycle_test(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    scenarios = [*split_csv(args.scenario), *split_csv(args.scenarios)]
    result = run_lifecycle_matrix(
        manifests,
        matrix=args.matrix,
        scenario_names=scenarios or None,
        platform_shape=args.platform_shape,
        agents=args.agents,
        keep_fake_roots=args.keep_fake_roots,
    )
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def runtime_smoke(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    result = run_runtime_smoke(
        manifests,
        skills=resolve_skill_filter(args, manifests),
        platform=args.platform,
        timeout=args.timeout,
    )
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def installed_runtime_smoke(args: argparse.Namespace, manifests: dict[str, Any]) -> int:
    result = run_installed_runtime_smoke(
        args.root,
        manifests,
        skills=resolve_skill_filter(args, manifests),
        agents=set(split_csv(args.agents)) if args.agents else None,
        platform=args.platform,
        timeout=args.timeout,
        require_complete_coverage=args.require_complete_coverage,
        require_functional=args.require_functional,
        live=args.live,
    )
    output(result, args)
    return 0 if result["status"] == "ok" else 1


def resolve_skill_filter(args: argparse.Namespace, manifests: dict[str, Any]) -> set[str] | None:
    raw = []
    if getattr(args, "skill", None):
        raw.append(args.skill)
    if getattr(args, "skills", None):
        raw.extend(split_csv(args.skills))
    if not raw:
        return None
    resolved = set()
    for item in raw:
        canonical = canonical_skill_name(item, manifests)
        if canonical is None and getattr(args, "command", None) in {"uninstall", "rollback"}:
            # Catalog removal must not strand managed installations. Only an
            # exact name already present in this root's journal is admissible;
            # ordinary install/plan selection remains catalog-only.
            state = load_state(args.root)
            records = lifecycle_records(state)
            run_id = getattr(args, "run", None)
            if args.command == "rollback" and run_id:
                records = [*records, *load_run_actions(args.root, state, run_id)]
            agents = set(split_csv(args.agents)) if getattr(args, "agents", None) else None
            if any(lifecycle_record_schema_issue(record) is None
                   and record.get("skill") == item
                   and (agents is None or record.get("agent") in agents)
                   for record in records):
                canonical = item
        if canonical is None:
            raise ValueError(f"unknown skill: {item}")
        resolved.add(canonical)
    return resolved


def resolve_artifact_filter(args: argparse.Namespace, manifests: dict[str, Any]) -> set[str] | None:
    raw = []
    if getattr(args, "artifact", None):
        raw.append(args.artifact)
    if getattr(args, "artifacts", None):
        raw.extend(split_csv(args.artifacts))
    if not raw:
        return None
    return {
        f"{artifact_type}:{name}"
        for artifact_type, name in (canonical_artifact_name(item, manifests) for item in raw)
    }


def required_tools_for(skills: list[str], manifests: dict[str, Any]) -> set[str]:
    return {
        item for item in required_dependencies_for(skills, manifests)
        if item in manifests["dependencies"]["tools"]
    }


def required_dependencies_for(skills: list[str], manifests: dict[str, Any]) -> set[str]:
    specs = manifests["skills"]["skills"]
    dependencies: set[str] = set()
    for skill in skills:
        dependencies.update(specs[skill].get("required_dependencies", []))
    return dependencies


def optional_dependencies_for(skills: list[str], manifests: dict[str, Any]) -> set[str]:
    specs = manifests["skills"]["skills"]
    dependencies: set[str] = set()
    for skill in skills:
        dependencies.update(specs[skill].get("optional_dependencies", []))
    return dependencies


def dependency_context(name: str, skills: list[str], manifests: dict[str, Any]) -> dict[str, Any]:
    specs = manifests["skills"]["skills"]
    required_by = sorted(
        skill for skill in skills if name in specs[skill].get("required_dependencies", [])
    )
    optional_for = sorted(
        skill for skill in skills if name in specs[skill].get("optional_dependencies", [])
    )
    related = sorted(set(required_by) | set(optional_for))
    return {
        "required_by": required_by,
        "optional_for": optional_for,
        "related_skills": related,
    }


def discover_dependency(
    name: str,
    required: bool,
    manifests: dict[str, Any],
    platform: str,
    python_command: str | None,
    root: Path,
) -> dict[str, Any]:
    tools = manifests["dependencies"].get("tools", {})
    packages = manifests["dependencies"].get("packages", {})
    if name in tools:
        result = discover_tool(name, tools[name], platform, root)
    elif name in packages:
        package = packages[name]
        if package.get("type") == "python":
            if not python_command:
                python = discover_tool("python-runtime", tools["python-runtime"], platform, root)
                python_command = python.get("command")
            result = discover_python_package(
                name,
                package["module"],
                python_command,
                platform=platform,
                root=root,
                python_candidates=python_candidates_for(package, manifests, platform),
                site_candidates=python_site_candidates_for(package, manifests, platform),
                modules=package.get("modules"),
                authoritative_first_existing=bool(package.get("authoritative_first_existing")),
            )
        elif package.get("type") == "tool":
            logical_tool = package.get("logical_tool")
            if logical_tool in tools:
                result = discover_tool(logical_tool, tools[logical_tool], platform, root)
                result["logical_name"] = name
            else:
                result = {
                    "logical_name": name,
                    "status": "unknown",
                    "reason": f"logical tool is not declared: {logical_tool}",
                }
        elif package.get("type") == "remote-service":
            result = {
                "logical_name": name,
                "status": "manual",
                "reason": "remote credentials or account state must be configured outside this repo",
            }
        elif package.get("type") == "manual-data":
            result = {
                "logical_name": name,
                "status": "manual",
                "reason": "local data or cache must be prepared outside this repo",
            }
        else:
            result = {"logical_name": name, "status": "unknown", "reason": "unknown package type"}
    else:
        result = {"logical_name": name, "status": "unknown", "reason": "dependency is not declared"}
    result["dependency"] = name
    result["required"] = required
    result["install_hint"] = install_hint(name, result)
    return result


def python_candidates_for(
    package: dict[str, Any],
    manifests: dict[str, Any],
    platform: str,
) -> list[str]:
    candidate_sets = manifests["dependencies"].get("python_candidate_sets", {})
    selected: list[str] = []
    candidate_set = package.get("candidate_set", "default")
    if candidate_set in candidate_sets:
        selected.extend(candidates_for_platform(candidate_sets[candidate_set], platform))
    explicit = package.get("python_candidates", {})
    if isinstance(explicit, dict):
            selected.extend(candidates_for_platform(explicit, platform))
    if "python-runtime" not in selected:
        selected.append("python-runtime")
    return selected


def python_site_candidates_for(
    package: dict[str, Any],
    manifests: dict[str, Any],
    platform: str,
) -> list[str]:
    candidate_sets = manifests["dependencies"].get("python_site_candidate_sets", {})
    selected: list[str] = []
    candidate_set = package.get("candidate_set", "default")
    if candidate_set in candidate_sets:
        selected.extend(candidates_for_platform(candidate_sets[candidate_set], platform))
    explicit = package.get("python_site_candidates", {})
    if isinstance(explicit, dict):
            selected.extend(candidates_for_platform(explicit, platform))
    return selected


def install_hint(name: str, result: dict[str, Any]) -> str:
    if result.get("status") == "ok":
        return "already available"
    hints = {
        "python-runtime": "install Python 3.10+ with ssl, venv, and pip",
        "powershell-runtime": "install PowerShell 5.1+ or PowerShell 7+",
        "node-runtime": "install Node.js 18+ with npm",
        "wsl-runtime": "enable WSL 2 and install a Linux distro",
        "sage-runtime": "install SageMath locally on Linux or inside WSL on Windows",
        "tex-runtime": "install TeX Live, MiKTeX, or another TeX distribution",
        "ocr-runtime": "install Tesseract OCR if OCR support is needed",
        "calibre-cli": "install Calibre command line tools",
        "git-cli": "install Git",
        "github-cli": "install GitHub CLI and authenticate it if needed",
        "ripgrep-cli": "install ripgrep",
        "getscipapers": "provision the getscipapers venv via the getscipapers-requester skill: run_skill.sh skills/getscipapers_requester/run_gsp_setup.sh setup (installs git+https://github.com/hoanganhduc/getscipapers.git@master)",
        "nvidia-smi-tool": "install NVIDIA drivers/tools if NVIDIA GPU detection is needed",
        "rocm-smi-tool": "install ROCm tools if AMD GPU detection is needed",
        "docling-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install docling",
        "docling-mcp-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install docling-mcp",
        "pypdfium2-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pypdfium2",
        "rapidocr-python-package": "install Docling rapidocr support in the selected Python environment: <selected-python> -m pip install 'docling[rapidocr]'",
        "networkx-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install networkx",
        "psutil-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install psutil",
        "pymupdf-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pymupdf",
        "pylatexenc-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pylatexenc",
        "shapely-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install shapely",
        "svgelements-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install svgelements",
        "numpy-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install numpy",
        "requests-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install requests",
        "vnu-eoffice-python-package": "install vnu-eoffice, requests, and beautifulsoup4 together in the selected Python environment",
        "course-hoanganhduc-python-package": "install course-hoanganhduc in the selected Python environment",
        "feedparser-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install feedparser",
        "pyzotero-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pyzotero",
        "pypdf2-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install PyPDF2",
        "pdfplumber-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pdfplumber",
        "pytest-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install pytest",
        "responses-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install responses",
        "google-api-python-client-package": "install the Python package in the selected Python environment: <selected-python> -m pip install google-api-python-client",
        "google-auth-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install google-auth",
        "ebooklib-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install ebooklib",
        "modal-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install modal",
        "lean-explore-python-package": "install the Python package in the selected Python environment: <selected-python> -m pip install lean-explore",
        "torch-python-package": "install torch in the selected Python environment; use the platform-appropriate PyTorch index",
        "torchvision-python-package": "install torchvision in the selected Python environment; use the platform-appropriate PyTorch index",
        "zotero-credentials": "configure Zotero credentials outside this repo",
        "modal-auth": "configure Modal authentication outside this repo",
        "leanexplore-auth": "configure LeanExplore API credentials outside this repo",
        "lean-explore-local-cache": "prepare LeanExplore local data outside this repo with lean-explore data fetch",
    }
    return hints.get(name, "install or configure this dependency, then rerun precheck")


def command_help() -> dict[str, Any]:
    commands = [
        "doctor",
        "antigravity-fixup",
        "provision-external",
        "provision-skill-python",
        "verify-skill-python",
        "precheck",
        "audit-system",
        "library-profile-audit",
        "plan",
        "install",
        "verify",
        "smoke",
        "rollback",
        "uninstall",
        "fake-root-lifecycle",
        "lifecycle-test",
        "runtime-smoke",
        "installed-runtime-smoke",
        "runtime-inventory",
        "delegate-agent",
        "validate-delegation-packet",
        "list-skills",
        "list-artifacts",
        "describe",
        "describe-artifact",
        "generate-docs",
        "docs-check",
        "openclaw-inventory",
        "openclaw-dry-run-manifest",
        "openclaw-approve-manifest",
        "openclaw-apply-manifest",
        "openclaw-uninstall-manifest",
        "openclaw-record-evidence",
        "openclaw-validate-evidence",
        "openclaw-persistence-check",
        "openclaw-target-probe",
        "openclaw-target-dry-run-manifest",
        "openclaw-target-approve-manifest",
        "openclaw-target-apply-manifest",
        "openclaw-target-uninstall-manifest",
    ]
    return {
        "usage": "make <target> ARGS=\"...\" or ./make.ps1 <command> ...",
        "commands": commands,
        "examples": [
            "make precheck ARGS=\"--profile research-core\"",
            "make install ARGS=\"--profile research-core --dry-run\"",
            "make describe ARGS=\"zotero\"",
            "make lifecycle-test ARGS=\"--matrix default --platform-shape all\"",
            "make delegate-agent ARGS=\"--provider auto --task 'review this claim' --dry-run\"",
            "make docs",
            "make docs-check",
        ],
    }


def interactive_precheck(result: dict[str, Any]) -> None:
    missing = [*result.get("missing_required", []), *result.get("missing_optional", [])]
    if not missing:
        print("precheck: no missing required or optional dependencies")
        return
    ignored = set(result.get("ignored_dependencies", []))
    skipped = set(result.get("skipped_dependencies", []))
    for item in missing:
        name = item["dependency"]
        print(f"missing dependency: {name}")
        print(f"hint: {item.get('install_hint')}")
        answer = input("press Enter after installing, 's' to skip this run, 'i' to ignore, 'q' to stop: ").strip().lower()
        if answer == "q":
            break
        if answer == "s":
            skipped.add(name)
        elif answer == "i":
            ignored.add(name)
    result["ignored_dependencies"] = sorted(ignored)
    result["skipped_dependencies"] = sorted(skipped)
    result["resume_hint"] = "rerun precheck to verify newly installed software"


def ensure_apply_allowed(args: argparse.Namespace) -> None:
    if getattr(args, "apply", False) and getattr(args, "dry_run", False):
        raise ValueError("--apply and --dry-run cannot be used together")
    if not args.apply:
        return
    if is_real_system_root(args.root) and not getattr(args, "real_system", False):
        raise ValueError("real-system writes require --real-system")


def is_real_system_root(root: Path) -> bool:
    return looks_like_real_system_root(root)


def confirm_install_process_understood(args: argparse.Namespace, plan: dict[str, Any]) -> None:
    if not args.apply:
        return
    counts = plan_counts(plan)
    operations = ", ".join(
        f"{name}={count}" for name, count in sorted(counts["operations"].items())
    ) or "none"
    message = f"""Install confirmation required

You are about to apply an ai-agents-skills install for:
  root: {args.root}
  planned actions: {counts["action_count"]}
  planned operations: {operations}

Installation process:
- Run `plan` or `install --dry-run` first to preview what will change.
- `install --apply` writes the planned managed skill files, support files,
  instruction blocks, and selected artifacts.
- After a successful apply, post-install smoke runs in mode
  `{args.post_install_smoke}` unless disabled. It reports verify, skill smoke,
  and offline runtime smoke results without rolling back automatically.
- Real home-directory writes require both `--apply` and `--real-system`.
- Existing unmanaged files are skipped unless you explicitly selected
  `--adopt`, `--backup-replace`, or `--migrate`.

Uninstall and rollback process:
- `uninstall` is a dry-run by default; applying it requires `--apply` and an
  explicit scope such as `--all`, `--skill`, `--skills`, `--artifact`, or
  `--artifacts`.
- `uninstall` restores installer backups when the installed artifact is
  unchanged, removes repo-managed blocks when user text was added around them,
  and leaves changed user-owned content in place.
- `rollback` uses the installer journal to reverse a recorded run or selected
  managed scope.

To confirm that you understand the installation and uninstall process, type
exactly:
{INSTALL_CONFIRMATION_PHRASE}

For non-interactive use (for example a backgrounded apply), set the
{INSTALL_CONFIRMATION_ENV} environment variable to this exact phrase instead.

Confirmation: """
    print(message, file=sys.stderr, end="")
    verify_install_confirmation("install")


def confirm_lifecycle_process_understood(
    args: argparse.Namespace,
    operation: str,
    preview: dict[str, Any] | None = None,
) -> None:
    if not args.apply:
        return
    scope = lifecycle_scope_summary(args)
    action_count = len(preview.get("actions", [])) if preview is not None else "unknown"
    message = f"""{operation.title()} confirmation required

You are about to apply an ai-agents-skills {operation} for:
  root: {args.root}
  scope: {scope}
  planned lifecycle actions: {action_count}

Process summary:
- `{operation}` is a dry-run by default; `--apply` performs file changes.
- Applied lifecycle commands affect only artifacts recorded in the installer
  state journal, scoped by the command arguments.
- Uninstall restores installer backups when the installed artifact is
  unchanged, removes repo-managed blocks when user text was added around them,
  and preserves changed user-owned content.
- Rollback reverses a recorded run or selected managed scope from the journal.
- Applied rollback requires an explicit scope such as `--all`, `--run`,
  `--skill`, `--skills`, `--artifact`, or `--artifacts`.
- Real home-directory writes require `--real-system`.

To confirm that you understand the installation and uninstall process, type
exactly:
{INSTALL_CONFIRMATION_PHRASE}

For non-interactive use (for example a backgrounded apply), set the
{INSTALL_CONFIRMATION_ENV} environment variable to this exact phrase instead.

Confirmation: """
    print(message, file=sys.stderr, end="")
    verify_install_confirmation(operation)


def confirm_uninstall_process_understood(args: argparse.Namespace, preview: dict[str, Any]) -> None:
    if not args.apply:
        return
    counts = uninstall_counts(preview)
    operations = ", ".join(
        f"{name}={count}" for name, count in sorted(counts["operations"].items())
    ) or "none"
    scope = uninstall_scope_summary(args)
    message = f"""Uninstall confirmation required

You are about to apply an ai-agents-skills uninstall for:
  root: {args.root}
  scope: {scope}
  planned uninstall actions: {counts["action_count"]}
  planned operations: {operations}

What uninstall does:
- `uninstall` reads `.ai-agents-skills/state.json` under the selected root.
- It acts only on recorded managed artifacts that match the requested scope.
- It restores installer backups when the installed artifact is missing or still
  matches the recorded installed signature.
- It deletes installer-created files only when they still match the recorded
  installed signature.
- It removes managed instruction blocks only when the block still matches the
  recorded managed block content.
- It unmanages adopted files without deleting them.
- It skips changed or suspicious artifacts and keeps their state records so you
  can inspect them later.

Safety boundary:
- Dry-run is the default; `--apply` is required to change files.
- Applied uninstall requires an explicit scope such as `--all`, `--skill`,
  `--skills`, `--artifact`, or `--artifacts`.
- Real home-directory writes require both `--apply` and `--real-system`.
- Uninstall does not roll back unrelated user edits outside recorded managed
  artifact paths.

To confirm that you understand the installation and uninstall process, type
exactly:
{INSTALL_CONFIRMATION_PHRASE}

For non-interactive use (for example a backgrounded apply), set the
{INSTALL_CONFIRMATION_ENV} environment variable to this exact phrase instead.

Confirmation: """
    print(message, file=sys.stderr, end="")
    verify_install_confirmation("uninstall")


def uninstall_counts(preview: dict[str, Any]) -> dict[str, Any]:
    actions = preview.get("actions", [])
    operations = Counter(action.get("operation") for action in actions)
    return {
        "action_count": len(actions),
        "operations": dict(sorted(operations.items(), key=lambda item: str(item[0]))),
    }


def uninstall_scope_summary(args: argparse.Namespace) -> str:
    parts = []
    if getattr(args, "all", False):
        parts.append("all managed artifacts")
    if getattr(args, "skill", None):
        parts.append(f"skill={args.skill}")
    if getattr(args, "skills", None):
        parts.append(f"skills={args.skills}")
    if getattr(args, "artifact", None):
        parts.append(f"artifact={args.artifact}")
    if getattr(args, "artifacts", None):
        parts.append(f"artifacts={args.artifacts}")
    if getattr(args, "agents", None):
        parts.append(f"agents={args.agents}")
    return ", ".join(parts) if parts else "unspecified"


def lifecycle_scope_summary(args: argparse.Namespace) -> str:
    parts = []
    if getattr(args, "all", False):
        parts.append("all managed artifacts")
    if getattr(args, "run", None):
        parts.append(f"run={args.run}")
    if getattr(args, "skill", None):
        parts.append(f"skill={args.skill}")
    if getattr(args, "skills", None):
        parts.append(f"skills={args.skills}")
    if getattr(args, "artifact", None):
        parts.append(f"artifact={args.artifact}")
    if getattr(args, "artifacts", None):
        parts.append(f"artifacts={args.artifacts}")
    if getattr(args, "agents", None):
        parts.append(f"agents={args.agents}")
    return ", ".join(parts) if parts else "unspecified"


def output(data: Any, args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        print_human(data)
    return 0


def normalize_global_flags(argv: list[str]) -> list[str]:
    """Allow selected global flags before or after the subcommand."""
    global_flags: list[str] = []
    remaining: list[str] = []
    value_flags = {"--root", "--platform", "--agents", "--agent"}
    bool_flags = {"--json"}
    i = 0
    while i < len(argv):
        item = argv[i]
        if item in bool_flags:
            global_flags.append(item)
            i += 1
            continue
        if item in value_flags:
            if i + 1 >= len(argv):
                remaining.append(item)
                i += 1
                continue
            global_flags.extend([item, argv[i + 1]])
            i += 2
            continue
        if any(item.startswith(flag + "=") for flag in value_flags):
            global_flags.append(item)
            i += 1
            continue
        remaining.append(item)
        i += 1
    return [*global_flags, *remaining]


def print_human(data: Any) -> None:
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                print(f"{key}: {json.dumps(value, indent=2, sort_keys=True)}")
            else:
                print(f"{key}: {value}")
    else:
        print(data)
