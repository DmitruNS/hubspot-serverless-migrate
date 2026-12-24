#!/usr/bin/env python3
"""Move HubSpot design manager serverless functions into a developer project.

On February 1, 2027 design manager serverless functions stop running and requests to
/_hcms/api/ fail. HubSpot can't migrate them automatically. This script does the
mechanical part: one *-hsmeta.json per endpoint, an async adapter around your
unchanged code, package.json, the secrets list, and every caller of /_hcms/api/.

    hs cms fetch / dm-backup                       # back up the design manager first
    hs project create --name my-functions --dest my-functions --project-base app \\
        --distribution private --auth static --platform-version 2026.09 \\
        --features app-function-endpoint
    python hs_migrate.py dm-backup --into my-functions

Zero dependencies. Python 3.8+.
Sources (checked 2026-12-24):
  https://developers.hubspot.com/changelog/sunsetting-design-manager-serverless-functions-and-older-node.js-runtimes-for-custom-code-actions
  https://developers.hubspot.com/docs/cms/reference/serverless-functions/migrate-design-manager-serverless-to-projects
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

# Packages the design manager preloaded; projects preload nothing.
PRELOADED = {"@hubspot/api-client": "^1.0.0-beta", "axios": "^0.19.2", "request": "^2.88.0", "requests": "^0.2.2"}
REQUIRE = re.compile(r"""(?:require\(\s*|from\s+|import\s+)['"]([^'"./][^'"]*)['"]""")
SKIP_DIRS = {".git", "node_modules", "dist", "build"}

CODE_WARNINGS = [
    (re.compile(r"context\.limits\b"), "context.limits no longer exists; handle HTTP 429 instead"),
    (re.compile(r"context\.secrets\b"), "context.secrets no longer exists; read secrets with process.env.NAME"),
    (re.compile(r"context\.endpoint\b"), "context.endpoint no longer exists"),
    (re.compile(r"context\.query\b"), "use context.params, not context.query"),
    (re.compile(r"\(\s*!?\s*context\.body\s*\)"), "context.body is now {} when the request has no body, not undefined; "
                                                    "check the fields you need"),
    (re.compile(r"x-client-ip", re.I), "x-client-ip is not passed any more; use true-client-ip"),
    (re.compile(r"['\"]Set-Cookie['\"]\s*:"), "'Set-Cookie' in the response: HubSpot says to test it on a live page, "
                                              "not only with direct requests"),
]
CALLER_EXT = {".html", ".htm", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".json", ".hubl", ".vue", ".svelte"}
HCMS = re.compile(r"/_hcms/api/([A-Za-z0-9_\-/]+)")


class Endpoint(NamedTuple):
    folder: str          # path of the .functions folder, relative to the backup root
    path: str            # endpoint path, e.g. events/update
    methods: List[str]
    file: str            # JS file name inside the folder
    secrets: List[str]
    env: List[str]
    runtime: str


class Plan(NamedTuple):
    endpoints: List[Endpoint]
    problems: List[str]


def norm_methods(value) -> List[str]:
    if value is None:
        return ["GET"]
    items = [value] if isinstance(value, str) else list(value)
    return sorted({m.upper() for m in items})


def read_backup(root: str) -> Plan:
    endpoints: List[Endpoint] = []
    problems: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        if not dirpath.endswith(".functions") or "serverless.json" not in filenames:
            continue
        rel = os.path.relpath(dirpath, root)
        try:
            with open(os.path.join(dirpath, "serverless.json"), encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError) as exc:
            problems.append(f"{rel}/serverless.json: can't read ({exc})")
            continue
        top_secrets = list(cfg.get("secrets") or [])
        top_env = list((cfg.get("environment") or {}).keys())
        for path, ep in sorted((cfg.get("endpoints") or {}).items()):
            file = (ep or {}).get("file")
            if not file or not os.path.isfile(os.path.join(dirpath, file)):
                problems.append(f"{rel}: endpoint '{path}' points to missing file '{file}'")
                continue
            secrets = sorted(set(top_secrets) | set(ep.get("secrets") or []))
            env = sorted(set(top_env) | set((ep.get("environment") or {}).keys()))
            endpoints.append(Endpoint(rel, path.strip("/"), norm_methods(ep.get("method")), file, secrets, env,
                                      str(cfg.get("runtime", ""))))
    seen: Dict[str, Endpoint] = {}
    for e in endpoints:
        if e.path in seen:
            problems.append(f"endpoint path '{e.path}' is defined in both {seen[e.path].folder} and {e.folder}; "
                            "paths are global across the account, keep one")
        seen[e.path] = e
    return Plan(endpoints, problems)


def slug(path: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-") or "root"


def uid_for(path: str, used: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", path.lower()).strip("_") or "root"
    uid, n = base, 2
    while uid in used:
        uid, n = f"{base}_{n}", n + 1
    used.add(uid)
    return uid


def adapter_js(legacy_require: str, source: str) -> str:
    return f"""// Generated by hubspot-serverless-migrate from {source}.
// The original code is unchanged in {legacy_require}.js. Design manager functions answered through
// sendResponse(); project functions return the response. This wrapper connects the two.
const legacy = require("{legacy_require}");

exports.main = async (context) =>
  new Promise((resolve, reject) => {{
    try {{
      const result = legacy.main(context, resolve);
      if (result && typeof result.then === "function") result.catch(reject);
    }} catch (err) {{
      reject(err);
    }}
  }});
"""


def scan_code(folder_abs: str) -> Tuple[List[str], Dict[str, str]]:
    warnings: List[str] = []
    packages: Dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(folder_abs):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in sorted(filenames):
            if not name.endswith((".js", ".cjs", ".mjs")):
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
            rel = os.path.relpath(path, os.path.dirname(folder_abs))
            for i, line in enumerate(lines, 1):
                for pat, msg in CODE_WARNINGS:
                    if pat.search(line):
                        warnings.append(f"{rel}:{i}: {msg}")
                for m in REQUIRE.finditer(line):
                    pkg = m.group(1)
                    pkg = "/".join(pkg.split("/")[:2]) if pkg.startswith("@") else pkg.split("/")[0]
                    if pkg in PRELOADED:
                        packages[pkg] = PRELOADED[pkg]
                    elif pkg not in ("fs", "path", "crypto", "http", "https", "url", "querystring", "util",
                                     "stream", "buffer", "os", "zlib", "events") and not pkg.startswith("node:"):
                        packages.setdefault(pkg, "*")
    return warnings, packages


def find_callers(root: str, skip: Sequence[str] = ()) -> List[Tuple[str, int, str]]:
    hits = []
    skip_abs = {os.path.abspath(s) for s in skip}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".functions")
                             and os.path.abspath(os.path.join(dirpath, d)) not in skip_abs)
        for name in sorted(filenames):
            if os.path.splitext(name)[1].lower() not in CALLER_EXT:
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    for m in HCMS.finditer(line):
                        hits.append((os.path.relpath(path, root), i, m.group(1)))
    return hits


def migrate(backup: str, project: str, theme: Optional[str] = None) -> str:
    funcs_dir = os.path.join(project, "src", "app", "functions")
    if not os.path.isfile(os.path.join(project, "hsproject.json")):
        raise SystemExit(f"{project} has no hsproject.json. Create the project first with `hs project create` "
                         "(command in the README).")
    plan = read_backup(backup)
    os.makedirs(funcs_dir, exist_ok=True)
    used_uids: set = set()
    warnings: List[str] = []
    packages: Dict[str, str] = {}
    all_secrets: set = set()
    env_keys: set = set()
    copied: set = set()
    rows = []
    for e in plan.endpoints:
        legacy_folder = os.path.join("legacy", slug(e.folder))
        if e.folder not in copied:
            src_abs = os.path.join(backup, e.folder)
            dst = os.path.join(funcs_dir, legacy_folder)
            if os.path.exists(dst):
                shutil.rmtree(dst)
            shutil.copytree(src_abs, dst, ignore=shutil.ignore_patterns("serverless.json", "node_modules"))
            w, p = scan_code(src_abs)
            warnings += w
            packages.update({k: v for k, v in p.items() if k not in packages or packages[k] == "*"})
            copied.add(e.folder)
        name = slug(e.path)
        uid = uid_for(e.path, used_uids)
        legacy_require = "./" + legacy_folder.replace(os.sep, "/") + "/" + os.path.splitext(e.file)[0]
        with open(os.path.join(funcs_dir, f"{name}.js"), "w", encoding="utf-8") as fh:
            fh.write(adapter_js(legacy_require, f"{e.folder}/{e.file}"))
        meta = {"uid": uid, "type": "app-function",
                "config": {"entrypoint": f"/app/functions/{name}.js", "secretKeys": sorted(set(e.secrets) | set(e.env)),
                           "endpoint": {"path": e.path, "methods": e.methods}}}
        with open(os.path.join(funcs_dir, f"{name}-hsmeta.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
            fh.write("\n")
        all_secrets |= set(e.secrets)
        env_keys |= set(e.env)
        rows.append((e, uid, name))

    pkg_path = os.path.join(funcs_dir, "package.json")
    pkg = {"name": "functions", "version": "1.0.0", "private": True, "dependencies": {}}
    if os.path.isfile(pkg_path):
        with open(pkg_path, encoding="utf-8") as fh:
            pkg = json.load(fh)
    deps = pkg.setdefault("dependencies", {})
    for k, v in sorted(packages.items()):
        deps.setdefault(k, v)
    with open(pkg_path, "w", encoding="utf-8") as fh:
        json.dump(pkg, fh, indent=2)
        fh.write("\n")

    callers = find_callers(theme or backup, skip=[project])
    report = render_report(rows, plan.problems, warnings, packages, all_secrets, env_keys, callers)
    with open(os.path.join(project, "MIGRATION.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    return report


def render_report(rows, problems, warnings, packages, secrets, env_keys, callers) -> str:
    out = ["# Design manager functions moved to this project", ""]
    out += ["| Old URL | New URL | Methods | Function file |", "|---|---|---|---|"]
    for e, uid, name in rows:
        out.append(f"| /_hcms/api/{e.path} | /hs/serverless/{e.path} | {', '.join(e.methods)} | "
                   f"src/app/functions/{name}.js (uid {uid}) |")
    if not rows:
        out.append("| none found | | | |")
    out += ["", "## Secrets", ""]
    if secrets:
        out.append("Existing account secrets are reused. Each one is listed in secretKeys:")
        out += [f"- {s}" for s in sorted(secrets)]
    if env_keys:
        out += ["", "These were `environment` values in serverless.json. Projects have no environment block, "
                    "so add each one as a secret, then read it with process.env as before:", "", "```"]
        out += [f"hs secret add {k}" for k in sorted(env_keys)]
        out.append("```")
    if not secrets and not env_keys:
        out.append("None.")
    out += ["", "## Packages", ""]
    if packages:
        out.append("Projects preload nothing. Added to src/app/functions/package.json:")
        for k, v in sorted(packages.items()):
            note = " (the version the design manager preloaded; update it after the move works)" if k in PRELOADED \
                else " (version unknown: set the one you used)"
            out.append(f"- {k} {v}{note}")
    else:
        out.append("None.")
    out += ["", "## Check by hand", ""]
    items = problems + warnings + [
        "Form posts with application/x-www-form-urlencoded get HTTP 415 on the new platform; send JSON.",
        "Requests now time out after 15 seconds instead of 10.",
    ]
    out += [f"- {w}" for w in items]
    out += ["", "## Pages and scripts that call /_hcms/api/", ""]
    if callers:
        out.append("Switch these to /hs/serverless/ after the new endpoint answers the same as the old one:")
        out += [f"- {p}:{line}  /_hcms/api/{ep}" for p, line, ep in callers]
    else:
        out.append("None found in the scanned folder. Also check site settings HTML, modules added outside the "
                   "design manager, and external apps.")
    out += ["", "## Next", "", "1. `hs project validate`, then `hs project upload`. Upload deploys right away.",
            "2. Call each new URL and compare with the old one.",
            "3. Switch the callers above one function at a time, then publish.",
            "4. Delete the old .functions folders only after the new endpoints work on the live site."]
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Move design manager serverless functions into a HubSpot project.")
    p.add_argument("backup", help="folder from `hs cms fetch` with your .functions folders")
    p.add_argument("--into", required=True, help="project folder created by `hs project create`")
    p.add_argument("--theme", help="folder to scan for /_hcms/api/ callers (default: the backup folder)")
    args = p.parse_args(argv)
    if not os.path.isdir(args.backup):
        print(f"hs_migrate: no such folder: {args.backup}", file=sys.stderr)
        return 2
    print(migrate(args.backup, args.into, args.theme))
    return 0


if __name__ == "__main__":
    sys.exit(main())
