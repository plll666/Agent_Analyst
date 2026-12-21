import argparse
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
OUTPUT = ROOT / ".test-artifacts" / "stack"


def wait_for(url, process=None):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"Service stopped before ready: {url}. See {OUTPUT}")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Service did not become ready: {url}. See {OUTPUT}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--existing-services", action="store_true")
    parser.add_argument("--local-storage", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--minio-binary")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "DATABASE_ADMIN_URL": "postgresql+asyncpg://postgres:test-only@127.0.0.1:55434/analyst_test",
        "DATABASE_RUNTIME_USER": "acceptance_runtime",
        "DATABASE_RUNTIME_PASSWORD": "acceptance-runtime-test-only-password",
        "DATABASE_MIGRATION_USER": "acceptance_migrator",
        "DATABASE_MIGRATION_PASSWORD": "acceptance-migration-test-only-password",
        "DATABASE_URL": "postgresql+asyncpg://acceptance_runtime:acceptance-runtime-test-only-password@127.0.0.1:55434/analyst_test",
        "TEST_DATABASE_URL": "postgresql+asyncpg://acceptance_runtime:acceptance-runtime-test-only-password@127.0.0.1:55434/analyst_test",
        "REDIS_URL": "redis://127.0.0.1:56384/0",
        "TEST_REDIS_URL": "redis://127.0.0.1:56384/1",
        "SECRET_KEY": "acceptance-isolated-secret-at-least-32-characters",
        "COOKIE_SECURE": "false",
        "LLM_BASE_URL": "http://127.0.0.1:8194/v1",
        "LLM_MODEL": "acceptance-fixture",
        "LLM_API_KEY": "test-only",
        "LLM_REASONING_SUPPORTED": "true",
        "LLM_REASONING_ADAPTER": "auto",
        "LLM_MAX_ATTEMPTS": "2",
        "LLM_TIMEOUT_SECONDS": "20",
        "STORAGE_BACKEND": "local" if args.local_storage else "s3",
        "IMPORT_STORAGE_DIR": str(OUTPUT / "objects"),
        "S3_ENDPOINT_URL": "http://127.0.0.1:59000",
        "S3_BUCKET": "acceptance-files",
        "S3_REGION": "us-east-1",
        "S3_ACCESS_KEY_ID": "acceptance-app",
        "MINIO_ROOT_USER": "acceptance",
        "MINIO_ROOT_PASSWORD": "acceptance-test-only",
        "MINIO_MC_BINARY": os.environ.get("MINIO_MC_BINARY", str(ROOT / ".defense-data/tools/mc")),
        "S3_SECRET_ACCESS_KEY": "acceptance-app-test-only-password-32-chars",
        "S3_SESSION_TOKEN": "",
        "VITE_USE_MOCKS": "false",
        "VITE_ACCEPTANCE_MODE": "true",
        "VITE_API_PROXY": "http://127.0.0.1:8104",
        "E2E_BASE_URL": "http://127.0.0.1:5184",
        "TLA_TOOLS_JAR": os.environ.get("TLA_TOOLS_JAR", "/opt/tla/tla2tools.jar"),
    }
    if not Path(env["TLA_TOOLS_JAR"]).is_file():
        raise RuntimeError("Set TLA_TOOLS_JAR to the real tla2tools.jar before acceptance")
    processes = []
    logs = []

    def start(name, command, cwd):
        log = (OUTPUT / f"{name}.log").open("w")
        logs.append(log)
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )
        processes.append(process)
        return process

    try:
        if not args.existing_services:
            command = [
                "docker",
                "compose",
                "-f",
                "compose.acceptance.yml",
                "up",
                "-d",
                "--build",
                "--wait",
            ]
            if args.local_storage or args.minio_binary:
                command += ["postgres", "redis"]
            subprocess.run(command, cwd=ROOT, check=True)
        python = str(BACKEND / ".venv" / "bin" / "python")
        subprocess.run(
            [python, "-m", "app.services.database_setup"], cwd=BACKEND, env=env, check=True
        )
        env = {
            key: value for key, value in env.items()
            if key == "DATABASE_URL" or not key.startswith(("DATABASE_", "POSTGRES_", "PG"))
        }
        if not args.local_storage:
            if args.minio_binary:
                minio_env = {
                    **env,
                    "MINIO_ROOT_USER": "acceptance",
                    "MINIO_ROOT_PASSWORD": "acceptance-test-only",
                }
                log = (OUTPUT / "minio.log").open("w")
                logs.append(log)
                process = subprocess.Popen(
                    [
                        args.minio_binary,
                        "server",
                        str(OUTPUT / "minio"),
                        "--address",
                        "127.0.0.1:59000",
                    ],
                    env=minio_env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                processes.append(process)
                wait_for("http://127.0.0.1:59000/minio/health/live", process)
            subprocess.run(
                [python, "-m", "app.services.minio_setup"], cwd=BACKEND, env=env, check=True
            )
        env = {key: value for key, value in env.items() if not key.startswith("MINIO_ROOT_")}
        provider = start(
            "provider",
            [
                python,
                "-m",
                "uvicorn",
                "tests.e2e.provider:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8194",
            ],
            BACKEND,
        )
        wait_for("http://127.0.0.1:8194/health", provider)
        api = start(
            "api",
            [python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8104"],
            BACKEND,
        )
        wait_for("http://127.0.0.1:8104/health", api)
        start(
            "worker",
            [str(BACKEND / ".venv" / "bin" / "arq"), "app.worker.main.WorkerSettings"],
            BACKEND,
        )
        frontend = start(
            "frontend",
            ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5184", "--strictPort"],
            ROOT / "frontend",
        )
        wait_for(env["E2E_BASE_URL"], frontend)
        print("Acceptance UI: http://127.0.0.1:5184 — deterministic test provider", flush=True)
        if args.serve:
            while all(process.poll() is None for process in processes):
                time.sleep(1)
            raise RuntimeError(f"A service stopped. See {OUTPUT}")
        subprocess.run(["npm", "run", "test:e2e"], cwd=ROOT / "frontend", env=env, check=True)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        for log in logs:
            log.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
