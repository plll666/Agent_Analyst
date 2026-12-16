import argparse
import os
import signal
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from dotenv import dotenv_values

from acceptance import wait_for

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
DATA = ROOT / ".defense-data"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=5185)
    parser.add_argument("--api-port", type=int, default=8105)
    parser.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    DATA.mkdir(exist_ok=True)
    pid_file = DATA / "server.pid"
    if args.stop:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGINT)
            except ProcessLookupError:
                pid_file.unlink(missing_ok=True)
        return
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text()), 0)
        except ProcessLookupError:
            pid_file.unlink(missing_ok=True)
        else:
            raise RuntimeError("Server is already running. Use --stop before restarting")
    logs = DATA / "logs"
    logs.mkdir(exist_ok=True)
    env = {
        **os.environ,
        **{key: value for key, value in dotenv_values(ROOT / ".env").items() if value is not None},
    }
    subprocess.run(["docker", "compose", "up", "-d", "postgres", "redis"], cwd=ROOT, check=True)
    backup_dir = DATA / "backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"before-start-{datetime.now(UTC):%Y%m%d-%H%M%S}.dump"
    with backup.open("wb") as stream:
        subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "postgres",
                "sh",
                "-c",
                'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc',
            ],
            cwd=ROOT,
            stdout=stream,
            check=True,
        )
    user = quote(env.get("POSTGRES_USER", "agent_analyst"), safe="")
    password = quote(env.get("POSTGRES_PASSWORD", "agent_analyst"), safe="")
    database = quote(env.get("POSTGRES_DB", "agent_analyst"), safe="")
    env.update(
        {
            "DATABASE_URL": env.get(
                "DEFENSE_DATABASE_URL",
                f"postgresql+asyncpg://{user}:{password}@127.0.0.1:{env.get('POSTGRES_PORT', '5432')}/{database}",
            ),
            "REDIS_URL": env.get(
                "DEFENSE_REDIS_URL", f"redis://127.0.0.1:{env.get('REDIS_PORT', '6379')}/0"
            ),
            "STORAGE_BACKEND": "s3",
            "S3_ENDPOINT_URL": env.get("DEFENSE_S3_ENDPOINT_URL", "http://127.0.0.1:9000"),
            "S3_BUCKET": env.get("S3_BUCKET", "agent-analyst-artifacts"),
            "S3_REGION": env.get("S3_REGION", "us-east-1"),
            "S3_ACCESS_KEY_ID": env.get("S3_ACCESS_KEY_ID", "agent_analyst"),
            "S3_SECRET_ACCESS_KEY": env.get("S3_SECRET_ACCESS_KEY", "agent_analyst"),
            "TLA_TOOLS_JAR": str(DATA / "tools" / "tla2tools.jar"),
            "VITE_API_PROXY": f"http://127.0.0.1:{args.api_port}",
            "VITE_USE_MOCKS": "false",
            "VITE_ACCEPTANCE_MODE": "true" if args.demo else "false",
        }
    )
    if not Path(env["TLA_TOOLS_JAR"]).is_file():
        raise RuntimeError("Place tla2tools.jar in .defense-data/tools before starting")
    if not args.demo and not all(
        env.get(key) for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    ):
        raise RuntimeError("Configure the LLM in .env or explicitly use --demo")
    python = str(BACKEND / ".venv" / "bin" / "python")
    processes = []
    handles = []

    def start(name, command, cwd, process_env=None):
        log = (logs / f"{name}.log").open("w")
        handles.append(log)
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=process_env or env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        processes.append(process)
        return process

    try:
        pid_file.write_text(str(os.getpid()))
        if "DEFENSE_S3_ENDPOINT_URL" not in env:
            binary = DATA / "tools" / "minio"
            if not binary.is_file():
                raise RuntimeError(
                    "Place the MinIO binary in .defense-data/tools or configure DEFENSE_S3_ENDPOINT_URL"
                )
            minio = start(
                "minio",
                [
                    str(binary),
                    "server",
                    str(DATA / "minio"),
                    "--address",
                    "127.0.0.1:9000",
                    "--console-address",
                    "127.0.0.1:9001",
                ],
                ROOT,
                {
                    **env,
                    "MINIO_ROOT_USER": env["S3_ACCESS_KEY_ID"],
                    "MINIO_ROOT_PASSWORD": env["S3_SECRET_ACCESS_KEY"],
                },
            )
            wait_for("http://127.0.0.1:9000/minio/health/live", minio)
        subprocess.run(["docker", "compose", "stop", "worker"], cwd=ROOT, check=True)
        subprocess.run(
            [python, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env, check=True
        )
        subprocess.run([python, "-m", "app.services.init_bucket"], cwd=BACKEND, env=env, check=True)
        if args.demo:
            env.update(
                {
                    "LLM_BASE_URL": "http://127.0.0.1:8195/v1",
                    "LLM_API_KEY": "test-only",
                    "LLM_MODEL": "defense-fixture",
                    "LLM_REASONING_SUPPORTED": "true",
                    "LLM_REASONING_ADAPTER": "auto",
                }
            )
            provider = start(
                "test-provider",
                [
                    python,
                    "-m",
                    "uvicorn",
                    "tests.e2e.provider:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8195",
                ],
                BACKEND,
            )
            wait_for("http://127.0.0.1:8195/health", provider)
        api = start(
            "api",
            [
                python,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.api_port),
            ],
            BACKEND,
        )
        wait_for(f"http://127.0.0.1:{args.api_port}/health", api)
        start(
            "worker",
            [str(BACKEND / ".venv" / "bin" / "arq"), "app.worker.main.WorkerSettings"],
            BACKEND,
        )
        web = start(
            "frontend",
            [
                "npm",
                "run",
                "dev",
                "--",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--strictPort",
            ],
            ROOT / "frontend",
        )
        wait_for(f"http://127.0.0.1:{args.port}", web)
        print(
            f"Project ready: http://127.0.0.1:{args.port} | LLM: {'explicit test provider' if args.demo else 'configured provider'}",
            flush=True,
        )
        print(f"Pre-migration database backup: {backup}", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(1)
        raise RuntimeError(f"A service stopped. Inspect logs in {logs}")
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
        for log in handles:
            log.close()
        pid_file.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
