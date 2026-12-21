from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from datetime import datetime, timezone


WORKDIR = Path(r"D:\xiangmudaima\zjy14\web")
OUTPUT = Path(__file__).resolve().parent


def run_command(name: str, command: list[str], timeout: int = 180) -> dict:
    started = datetime.now(timezone.utc).isoformat()
    start_clock = time.perf_counter()
    exit_code = None
    timed_out = False
    try:
        completed = subprocess.run(
            command,
            cwd=WORKDIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
            env={**os.environ, "NO_COLOR": "1"},
        )
        output = completed.stdout.decode("utf-8", errors="replace")
        exit_code = completed.returncode
    except subprocess.TimeoutExpired as error:
        output = (error.stdout or b"").decode("utf-8", errors="replace")
        timed_out = True
    except OSError as error:
        output = f"{type(error).__name__}: {error}\n"
    record = {
        "name": name,
        "cwd": str(WORKDIR),
        "argv": command,
        "started_at_utc": started,
        "ended_at_utc": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": round(time.perf_counter() - start_clock, 3),
        "exit_code": exit_code,
        "timed_out": timed_out,
        "log": str(OUTPUT / f"{name}.log"),
    }
    (OUTPUT / f"{name}.log").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n\n" + output,
        encoding="utf-8",
    )
    print(json.dumps(record, ensure_ascii=False))
    return record


def main() -> None:
    node = shutil.which("node.exe")
    npm = shutil.which("npm.cmd")
    if not node or not npm:
        raise RuntimeError("node.exe or npm.cmd is unavailable")
    records = [
        run_command("node_version", [node, "--version"]),
        run_command("npm_version", [npm, "--version"]),
        run_command("dependency_inventory", [npm, "ls", "--depth=0", "--json"]),
        run_command("typecheck", [npm, "run", "typecheck"]),
        run_command("build", [npm, "run", "build"]),
    ]
    artifacts = []
    for artifact in sorted((WORKDIR / "dist").rglob("*")):
        if artifact.is_file():
            artifacts.append({
                "path": str(artifact.relative_to(WORKDIR)),
                "bytes": artifact.stat().st_size,
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            })
    inventory_log = (OUTPUT / "dependency_inventory.log").read_text(encoding="utf-8")
    inventory_json = inventory_log.split("\n\n", maxsplit=1)[1].split("\n> zjy14-web", maxsplit=1)[0]
    inventory = json.loads(inventory_json)
    versions = {}
    for package_name in ("react", "react-dom", "react-router-dom", "vite", "typescript"):
        package_info = inventory.get("dependencies", {}).get(package_name)
        if package_info:
            versions[package_name] = package_info.get("version")
    summary = {
        "run_id": "20261216-connected-r01",
        "scope": "Existing frontend typecheck, production build, and dependency inventory only",
        "applicable_agents_files_found": [],
        "dependency_install_performed": False,
        "installed_top_level_package_versions": versions,
        "npm_ls_exit_code": records[2]["exit_code"],
        "npm_ls_top_level_problems": inventory.get("problems", []),
        "npm_ls_problem_count": len(inventory.get("problems", [])),
        "npm_ls_exit_note": "npm ls --depth=0 returned zero despite reporting extraneous nested packages; no install or cleanup was performed.",
        "product_source_modified": False,
        "invocation_note": "PowerShell npm.ps1 was blocked by execution policy; npm.cmd worked without changing policy.",
        "commands": records,
        "package_lock_sha256": hashlib.sha256((WORKDIR / "package-lock.json").read_bytes()).hexdigest(),
        "build_artifacts": artifacts,
        "supported_case_subscope": "UI-04 production buildability prerequisite only",
        "not_tested": [
            "Browser rendering, responsive layout, first-screen latency, console errors",
            "Real API requests, authentication, model readiness, CRUD correctness",
            "Streaming playback, cancellation, cross-page or network recovery",
            "Production serving and reverse-proxy configuration",
        ],
    }
    (OUTPUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
