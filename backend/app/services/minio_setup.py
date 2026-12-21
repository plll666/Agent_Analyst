import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from app.config import get_settings
from app.services.init_bucket import main as initialize_bucket


def runtime_policy(bucket: str) -> dict[str, object]:
    """Grant object reads and conditional writes only in the application bucket."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject"],
                "Resource": [f"arn:aws:s3:::{bucket}/*"],
            }
        ],
    }


def main() -> None:
    """Bootstrap local MinIO with separate operator and application identities."""
    settings = get_settings()
    endpoint = settings.s3_endpoint_url or ""
    if urlparse(endpoint).hostname not in {"minio", "localhost", "127.0.0.1"}:
        return
    root_user = os.environ.get("MINIO_ROOT_USER", "")
    root_password = os.environ.get("MINIO_ROOT_PASSWORD", "")
    user = settings.s3_access_key_id or ""
    password = settings.s3_secret_access_key or ""
    if not root_user or len(root_password) < 16 or not user or len(password) < 32:
        raise RuntimeError("Configure separate MinIO operator and runtime credentials")
    if user == root_user:
        raise RuntimeError("The application must not use the MinIO root identity")
    with tempfile.TemporaryDirectory(prefix="minio-bootstrap-") as directory:
        config = Path(directory) / "config.json"
        config.write_text(
            json.dumps(
                {
                    "version": "10",
                    "aliases": {
                        "bootstrap": {
                            "url": endpoint,
                            "accessKey": root_user,
                            "secretKey": root_password,
                            "api": "S3v4",
                            "path": "auto",
                        }
                    },
                }
            )
        )
        config.chmod(0o600)
        policy = Path(directory) / "runtime-policy.json"
        policy.write_text(json.dumps(runtime_policy(settings.s3_bucket)))
        command = [os.environ.get("MINIO_MC_BINARY", "mc"), "--config-dir", directory]
        commands = [
            ["admin", "user", "add", "bootstrap"],
            ["admin", "policy", "create", "bootstrap", "agent-analyst-runtime", str(policy)],
            ["admin", "policy", "attach", "bootstrap", "agent-analyst-runtime", "--user", user],
        ]
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "LANG", "TMPDIR"}
        }
        for arguments in commands:
            credentials = (
                f"{user}\n{password}\n".encode()
                if arguments[:3] == ["admin", "user", "add"]
                else None
            )
            result = subprocess.run(
                [*command, *arguments],
                input=credentials,
                env=environment,
                capture_output=True,
                check=False,
                timeout=30,
            )
            if result.returncode:
                raise RuntimeError("MinIO runtime identity setup failed")
    os.environ["S3_ACCESS_KEY_ID"] = root_user
    os.environ["S3_SECRET_ACCESS_KEY"] = root_password
    get_settings.cache_clear()
    try:
        initialize_bucket()
    finally:
        os.environ["S3_ACCESS_KEY_ID"] = user
        os.environ["S3_SECRET_ACCESS_KEY"] = password
        get_settings.cache_clear()


if __name__ == "__main__":
    main()
