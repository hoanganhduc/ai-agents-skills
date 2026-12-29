#!/usr/bin/env python3
"""Review and deposit public research records. Sandbox is the default."""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import zenodo_package as package
import zenodo_api as api


def parser():
    p = argparse.ArgumentParser(prog="zenodo-submit", allow_abbrev=False, description=__doc__)
    p.add_argument("--production", action="store_true", help="explicitly target zenodo.org before the command")
    commands = p.add_subparsers(dest="command", required=True)

    def add(name, description):
        return commands.add_parser(name, help=description, allow_abbrev=False)

    doctor = add("doctor", "check local readiness or probe authenticated read access")
    doctor.add_argument("--probe", action="store_true")
    licenses = add("licenses", "search the public license catalogue")
    licenses.add_argument("--query", required=True)
    for name in ("prepare", "from-artifact", "from-companion"):
        cmd = add(name, "create a new local package without contacting Zenodo")
        if name == "prepare":
            cmd.add_argument("--manifest", required=True)
        if name == "from-artifact":
            cmd.add_argument("--bundle", required=True)
        if name == "from-companion":
            cmd.add_argument("--repo", required=True)
            cmd.add_argument("--type", choices=package.TYPES, default="software")
            cmd.add_argument("--file", action="append", default=[], help="explicit additional repository-relative data file")
            cmd.add_argument("--evidence", help="verification.json from the matching Verify workflow")
        cmd.add_argument("--out", required=True)
        answers = cmd.add_mutually_exclusive_group()
        answers.add_argument("--answers", help="approved local metadata and rights choices as JSON, or - for stdin")
        answers.add_argument("--ask", action="store_true", help="select metadata, DOI and rights interactively")
    add("choices", "list decisions before each operation").add_argument("package", nargs="?")
    for name in ("plan", "stage", "new-version", "edit-metadata"):
        cmd = add(name, "plan first; only an explicit approved hash can authorize a draft operation")
        if name in ("new-version", "edit-metadata"):
            cmd.add_argument("record_id")
            if name == "new-version":
                cmd.add_argument("--package", required=True)
            else:
                cmd.add_argument("--metadata", required=True, help="JSON object of metadata changes")
        else:
            cmd.add_argument("package")
        if name != "edit-metadata":
            cmd.add_argument("--draft-id", help="bind a previously reserved draft to the reviewed package")
        if name != "plan":
            cmd.add_argument("--plan-sha256", required=name == "stage")
            cmd.add_argument("--confirm-upload", action="store_true", required=name == "stage",
                             help="authorize draft and upload changes only")
    for name in ("status", "verify", "receipt", "publish"):
        cmd = add(name, {"status": "inspect an existing deposit or reconcile publication",
                         "verify": "read the complete draft and generate a review hash",
                         "receipt": "read a local receipt using a record ID or plan hash",
                         "publish": "publish a separately reviewed draft"}[name])
        cmd.add_argument("record_id")
        if name == "publish":
            cmd.add_argument("--review-sha256", required=True)
            cmd.add_argument("--confirm-publish", action="store_true", required=True)
    return p


def run(args, token):
    client = api.Client("production" if args.production else "sandbox", token)
    cmd = args.command
    if cmd == "doctor":
        result = {"status": "ok", "credential_present": bool(token), "network_required": args.probe,
                  "authenticated_read": False, "write_permissions_verified": False}
        if args.probe:
            result.update(client.probe())
        return result
    if cmd == "licenses":
        return {"licenses": client.licenses(args.query)}
    if cmd in ("prepare", "from-companion", "from-artifact"):
        return package.prepare(args, token)
    if cmd == "choices":
        result = {"choices": package.choices(), "network_required": False}
        if args.package:
            base = package.path_of(args.package)
            spec = package.decode(package.read(base / "zenodo-submit.json"))
            result.update(metadata=package.decode(package.read(base / "metadata.json")), selections=spec)
            package.screen(package.encode(result), token)
        return result
    if cmd == "plan":
        return {**api.describe(api.make_plan(client, args)), "choices": package.choices()}
    if cmd in ("new-version", "edit-metadata", "stage"):
        if not args.confirm_upload and not args.plan_sha256:
            return {**api.describe(api.make_plan(client, args)), "choices": package.choices()}
        package.require(args.confirm_upload and args.plan_sha256, "need --confirm-upload and --plan-sha256 together")
        return api.stage(client, args)
    return api.operation(client, cmd, args.record_id, getattr(args, "review_sha256", None))


def main(argv=None):
    args = parser().parse_args(argv)
    production = os.environ.pop("ZENODO_TOKEN", "")
    sandbox = os.environ.pop("ZENODO_SANDBOX_TOKEN", "")
    token = production if args.production else sandbox
    env = "production" if args.production else "sandbox"
    try:
        result = run(args, token)
        text = json.dumps({"ok": True, "environment": env, **result}, indent=2, ensure_ascii=False, allow_nan=False)
        package.require(not token or token not in text, "credential in output refused")
    except package.Refused as error:
        print(json.dumps({"ok": False, "environment": env, "error": str(error)}))
        return 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, EOFError, OverflowError,
            RecursionError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile,
            http.client.HTTPException) as error:
        print(json.dumps({"ok": False, "environment": env, "error": type(error).__name__,
                          "hint": "Check the local receipt and Zenodo account before any retry."}))
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
