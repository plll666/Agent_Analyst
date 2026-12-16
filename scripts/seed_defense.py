import argparse
import json
import secrets
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".defense-data" / "presentation.json"


def wait_for_run(client, project_id, identifier):
    deadline = time.monotonic() + 1000
    while time.monotonic() < deadline:
        response = client.get(f"/api/projects/{project_id}/verifications")
        response.raise_for_status()
        record = next(
            item for item in response.json()["items"] if item["id"] == identifier
        )
        if record["status"] != "PENDING":
            print(f"Run {identifier}: {record['status']}", flush=True)
            return record
        time.sleep(2)
    raise RuntimeError(
        "Analysis has not finished; its saved progress remains available in the UI"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--analyze", action="store_true")
    args = parser.parse_args()
    private = PRIVATE.with_name("presentation-demo.json") if args.demo else PRIVATE
    url = args.url or (
        "http://127.0.0.1:8104" if args.demo else "http://127.0.0.1:8105"
    )
    data = (
        json.loads(private.read_text())
        if private.exists()
        else {
            "email": f"defense-{uuid.uuid4().hex[:8]}@example.com",
            "password": secrets.token_urlsafe(18),
        }
    )
    private.parent.mkdir(exist_ok=True)

    def persist():
        private.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        private.chmod(0o600)

    persist()
    with httpx.Client(base_url=url, timeout=60) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": data["email"], "password": data["password"]},
        )
        if login.status_code == 401:
            login = client.post(
                "/api/auth/register",
                json={
                    "email": data["email"],
                    "password": data["password"],
                    "display_name": "Защита проекта",
                },
            )
        login.raise_for_status()
        if data.get("project_id"):
            existing = client.get(f"/api/projects/{data['project_id']}")
            if existing.status_code == 404:
                data = {"email": data["email"], "password": data["password"]}
                persist()
            else:
                existing.raise_for_status()
        if not data.get("project_id"):
            response = client.post(
                "/api/projects",
                json={
                    "name": "Защита: отмена и исполнение заявки",
                    "description": "Два варианта требования: противоречие и явное исправление. Реальная формальная проверка конечной модели.",
                },
            )
            response.raise_for_status()
            data["project_id"] = response.json()["id"]
            persist()
        project_id = data["project_id"]
        for index, source in enumerate(("01-conflict", "02-fixed")):
            key = f"requirement_{index + 1}"
            if index == 1 and not args.analyze:
                break
            if not data.get(key):
                filename = ROOT / "output" / "pdf" / f"{source}.pdf"
                with filename.open("rb") as stream:
                    response = client.post(
                        f"/api/projects/{project_id}/requirement-imports",
                        files={"file": (filename.name, stream, "application/pdf")},
                    )
                response.raise_for_status()
                imported = response.json()
                response = client.post(
                    f"/api/projects/{project_id}/requirements",
                    json={
                        "raw_text": imported["raw_text"],
                        "source_import_id": imported["id"],
                        "base_requirement_id": data.get("requirement_1"),
                    },
                )
                response.raise_for_status()
                data[key] = response.json()["id"]
                persist()
            if args.analyze:
                run_key = f"verification_{index + 1}"
                if not data.get(run_key):
                    response = client.post(
                        f"/api/projects/{project_id}/analyses",
                        json={"requirement_id": data[key], "reasoning": False},
                        headers={
                            "Idempotency-Key": str(
                                uuid.uuid5(
                                    uuid.NAMESPACE_URL, f"{project_id}/{key}/off"
                                )
                            )
                        },
                    )
                    response.raise_for_status()
                    data[run_key] = response.json()["id"]
                    persist()
                result = wait_for_run(client, project_id, data[run_key])
                data[f"result_{index + 1}"] = result["status"]
                persist()
                expected = "PROPERTY_VIOLATED" if index == 0 else "PROPERTY_HOLDS"
                if result["status"] != expected:
                    raise RuntimeError(
                        f"Expected {expected}, received {result['status']}. Inspect the saved report; no successful result is substituted."
                    )
    port = 5184 if args.demo else 5185
    print(
        f"Presentation project: http://127.0.0.1:{port}/projects/{data['project_id']}"
    )
    print(f"Private sign-in details: {private}")


if __name__ == "__main__":
    main()
