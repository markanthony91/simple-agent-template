"""Apply Phase 06 settings only to the disposable Railway project and its four services."""

import json
import secrets
import subprocess

PROJECT = "918b9c21-4d05-4b5f-8b3f-d9e959c2a7a3"
ENVIRONMENT = "36875a10-6abe-4b0e-bd9f-6df70c37a347"
SERVICES = {
    "lab-db": "8bbf3e7f-676d-4ea7-ac44-4c91f69c7975",
    "lab-cache": "8905c22a-0cbc-4e55-807d-8866e99ee198",
    "runtime-api": "07d8a662-5562-4458-8f22-d68bc746007e",
    "runtime-worker": "53ddb007-88a8-4e6a-9267-aa327fdf2f69",
}


def apply(operation, mutation, values):
    result = subprocess.run(
        ["railway", "api", mutation, "--variables", "@-", "--compact"],
        input=json.dumps(values),
        capture_output=True,
        text=True,
    )
    if result.returncode or json.loads(result.stdout)["data"][operation] is not True:
        raise SystemExit(
            f"{operation} failed for the isolated lab; verify Railway access"
        )


def main():
    db_password, cache_password, api_token, storage_token = (
        secrets.token_hex(32) for _ in range(4)
    )
    runtime_vars = {
        "PORT": "2024",
        "OSS_RUNTIME_ENABLED": "true",
        "OSS_RUNTIME_API_TOKEN": api_token,
        "OSS_RUNTIME_FAIR_QUEUE_ENABLED": "true",
        "OSS_RUNTIME_REDIS_ENABLED": "true",
        "OSS_RUNTIME_REDIS_URL": f"redis://:{cache_password}@lab-cache.railway.internal:6379/1",
        "OSS_RUNTIME_REDIS_DB": "1",
        "SESSION_BACKEND": "postgres",
        "SESSION_DATABASE_URL": f"postgresql://lab:{db_password}@lab-db.railway.internal:5432/lab",
        "LANGGRAPH_STRICT_MSGPACK": "true",
        "LANGSMITH_TRACING": "false",
        "LLM_MODEL": "synthetic",
        "LLM_API_KEY": "local-synthetic",
        "LLM_BASE_URL": "http://runtime-api.railway.internal:20501/v1",
        "RUNTIME_REPLICA_STORAGE_TOKEN": storage_token,
    }
    variables = {
        "lab-db": {
            "POSTGRES_DB": "lab",
            "POSTGRES_USER": "lab",
            "POSTGRES_PASSWORD": db_password,
        },
        "lab-cache": {"REDIS_PASSWORD": cache_password},
        "runtime-api": {
            **runtime_vars,
            "OSS_RUNTIME_SEPARATE_CHAT_WORKERS": "true",
            "OSS_RUNTIME_WORKERS": "1",
        },
        "runtime-worker": {
            **runtime_vars,
            "OSS_RUNTIME_WORKER_ONLY": "true",
            "OSS_RUNTIME_WORKERS": "2",
            "RUNTIME_REPLICA_STORAGE_URL": "http://runtime-api.railway.internal:2024",
            "OSS_RUNTIME_WORKER_DRAIN_SECONDS": "35",
        },
    }
    for name, service in SERVICES.items():
        apply(
            "variableCollectionUpsert",
            "mutation($input:VariableCollectionUpsertInput!){variableCollectionUpsert(input:$input)}",
            {
                "input": {
                    "projectId": PROJECT,
                    "environmentId": ENVIRONMENT,
                    "serviceId": service,
                    "variables": variables[name],
                    "skipDeploys": True,
                }
            },
        )
        commands = {
            "lab-db": "docker-entrypoint.sh postgres -c max_connections=120",
            "lab-cache": """sh -c 'exec redis-server --save "" --appendonly no --requirepass "$REDIS_PASSWORD"'""",
            "runtime-api": "python -m scripts.railway_scale_lab api",
            "runtime-worker": "python -m scripts.railway_scale_lab worker",
        }
        deploy = {"startCommand": commands[name], "sleepApplication": False}
        if name.startswith("runtime-"):
            deploy.update(healthcheckPath="/info", healthcheckTimeout=75)
        if name == "runtime-worker":
            deploy["drainingSeconds"] = 50
        apply(
            "serviceInstanceUpdate",
            "mutation($s:String!,$e:String!,$i:ServiceInstanceUpdateInput!){"
            "serviceInstanceUpdate(serviceId:$s,environmentId:$e,input:$i)}",
            {"s": service, "e": ENVIRONMENT, "i": deploy},
        )
        print(f"Configured {name}", flush=True)


if __name__ == "__main__":
    main()
