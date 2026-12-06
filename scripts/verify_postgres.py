"""One-command isolated PostgreSQL + two real HTTP worker verification."""

import json
import os
import platform
import secrets
import subprocess
import sys
import time
from pathlib import Path
from xml.etree import ElementTree


def main():
    name = "clauseguard-verify-" + secrets.token_hex(4)
    password = secrets.token_hex(24)

    def docker(*args):
        r = subprocess.run(["docker", *args], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("Docker operation failed: " + r.stderr[-500:])
        return r.stdout.strip()

    try:
        print("Starting dedicated PostgreSQL container", flush=True)
        docker(
            "run",
            "-d",
            "--name",
            name,
            "-p",
            "127.0.0.1::5432",
            "-e",
            "POSTGRES_USER=verify",
            "-e",
            "POSTGRES_PASSWORD=" + password,
            "-e",
            "POSTGRES_DB=clauseguard_verify",
            "postgres:16-alpine",
        )
        for _ in range(60):
            r = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "verify", "-d", "clauseguard_verify"],
                capture_output=True,
            )
            if not r.returncode:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("PostgreSQL startup timeout")
        port = json.loads(docker("inspect", name))[0]["NetworkSettings"]["Ports"]["5432/tcp"][0][
            "HostPort"
        ]
        env = dict(
            os.environ,
            TEST_POSTGRES_URL=f"postgresql+asyncpg://verify:{password}@127.0.0.1:{port}/clauseguard_verify",
        )
        Path("scratch").mkdir(exist_ok=True)
        print("Running migration, cross-worker, concurrency and rollback checks", flush=True)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/integration/test_postgres_confirmation.py",
                "-q",
                "--junitxml=scratch/postgres-verification.xml",
            ],
            env=env,
        )
        root = ElementTree.parse("scratch/postgres-verification.xml").getroot()
        cases = list(root.iter("testcase"))
        revision = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True)
        status = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)
        report = {
            "commit": revision.stdout.strip(),
            "working_tree_dirty": bool(status.stdout.strip()),
            "python": platform.python_version(),
            "postgres_version": docker("exec", name, "postgres", "--version"),
            "worker_count": 2,
            "parallel_confirmations": 8,
            "parallel_rounds": 5,
            "exit_code": result.returncode,
            "cases": [
                {
                    "name": case.get("name"),
                    "passed": case.find("failure") is None
                    and case.find("error") is None
                    and case.find("skipped") is None,
                }
                for case in cases
            ],
            "limitations": "Local two-process HTTP verification; not database HA, power-loss or load testing.",
        }
        Path("scratch/postgres-verification.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        raise SystemExit(result.returncode)
    finally:
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        print("Dedicated container removed; normal application data preserved", flush=True)


if __name__ == "__main__":
    main()
