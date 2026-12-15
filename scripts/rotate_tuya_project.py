# FILE_BUILD: bld-20261215T0808Z-4a9c2e10 | scripts/rotate_tuya_project.py
import datetime
import json
import os
from typing import Any


DEFAULT_YDB_ENDPOINT = "grpcs://ydb.serverless.yandexcloud.net:2135"
DEFAULT_YDB_DATABASE = "/ru-central1/b1gkboi7c3gsfri54ep9/etnu729ga3o5ar7gemj5"
DEFAULT_SMART_IC_FUNCTION_ID = "d4ensdk8cb5f84c9p6b8"
DEFAULT_TUYA_API_BASE = "https://openapi.tuyaeu.com"


def normalize_ydb_endpoint(raw: str) -> str:
    ep = str(raw or "").strip()
    if "?" in ep:
        ep = ep.split("?", 1)[0].strip()
    if ep.startswith("rpcs://"):
        ep = "grpcs://" + ep[len("rpcs://"):]
    elif ep.startswith("rpc://"):
        ep = "grpc://" + ep[len("rpc://"):]
    return ep or DEFAULT_YDB_ENDPOINT


def resolve_target_credentials(environ: dict[str, str] | None = None) -> tuple[str, str, str, str]:
    env = os.environ if environ is None else environ
    target = str(env.get("TARGET_PROJECT") or "").strip().lower()
    if target not in ("primary", "backup"):
        raise SystemExit(f"Unsupported TARGET_PROJECT: {target}")
    prefix = "PRIMARY" if target == "primary" else "BACKUP"
    cid = str(env.get(f"{prefix}_ID") or "").strip()
    csec = str(env.get(f"{prefix}_SECRET") or "").strip()
    api_base = (str(env.get(f"{prefix}_API_BASE") or "").strip() or DEFAULT_TUYA_API_BASE).rstrip("/")
    if not cid or not csec:
        raise SystemExit(f"Missing TUYA_{prefix}_CLIENT_ID or TUYA_{prefix}_SECRET")
    return target, cid, csec, api_base


def upsert_tuya_secrets(ydb_endpoint: str, ydb_database: str, creds: Any, api_base: str, cid: str, csec: str) -> None:
    import ydb

    endpoint = normalize_ydb_endpoint(ydb_endpoint)
    driver = ydb.Driver(ydb.DriverConfig(endpoint=endpoint, database=ydb_database, credentials=creds))
    try:
        try:
            driver.wait(timeout=15.0, fail_fast=False)
        except Exception as exc:
            details = ""
            try:
                details = driver.discovery_debug_details()
            except Exception:
                details = "unavailable"
            raise RuntimeError(
                f"YDB connect failed (endpoint={endpoint}, database={ydb_database}): {exc}; discovery={details}"
            ) from exc

        pool = ydb.SessionPool(driver)

        def _op(session):
            q = """
            DECLARE $api_base AS Utf8;
            DECLARE $client_id AS Utf8;
            DECLARE $client_secret AS Utf8;
            UPSERT INTO base_secrets (scope, secret_key, secret_value, updated_at)
            VALUES
                ("tuya"u, "api_base"u, $api_base, CurrentUtcTimestamp()),
                ("tuya"u, "client_id"u, $client_id, CurrentUtcTimestamp()),
                ("tuya"u, "client_secret"u, $client_secret, CurrentUtcTimestamp());
            """
            prepared = session.prepare(q)
            session.transaction().execute(
                prepared,
                {"$api_base": api_base, "$client_id": cid, "$client_secret": csec},
                commit_tx=True,
            )

        pool.retry_operation_sync(_op)
    finally:
        driver.stop()


def pick_latest_version(versions: list[Any], fn_id: str) -> Any:
    v = next((x for x in versions if "$latest" in list(x.tags) and x.service_account_id), None)
    v = v or next((x for x in versions if x.service_account_id), None)
    if not v:
        raise RuntimeError(f"No previous version with service_account_id found for {fn_id}")
    return v


def build_create_version_request(fn_id: str, prev: Any, obj_key: str, rotated_at: str) -> Any:
    from google.protobuf.duration_pb2 import Duration
    from yandex.cloud.serverless.functions.v1 import function_pb2, function_service_pb2

    env_dict = dict(prev.environment)
    env_dict["TUYA_ROTATED_AT"] = rotated_at
    timeout_sec = prev.execution_timeout.seconds if prev.execution_timeout and prev.execution_timeout.seconds > 0 else 30
    mem_bytes = prev.resources.memory if prev.resources and prev.resources.memory > 0 else 268435456
    return function_service_pb2.CreateFunctionVersionRequest(
        function_id=fn_id,
        runtime=prev.runtime or "python312",
        entrypoint=prev.entrypoint or "index.handler",
        resources=function_pb2.Resources(memory=mem_bytes),
        execution_timeout=Duration(seconds=timeout_sec),
        service_account_id=prev.service_account_id,
        environment=env_dict,
        mounts=list(prev.mounts),
        package=function_pb2.Package(bucket_name="prana-co2-config-logs", object_name=obj_key),
    )


def main() -> None:
    import ydb
    import yandexcloud
    from yandex.cloud.serverless.functions.v1 import function_service_pb2, function_service_pb2_grpc

    target, cid, csec, api_base = resolve_target_credentials()
    sa_json_raw = str(os.environ.get("YC_SA_JSON_CREDENTIALS") or "").strip()
    prana_fn_id = str(os.environ.get("PRANA_FUNCTION_ID") or "").strip()
    if not sa_json_raw or not prana_fn_id:
        raise SystemExit("Missing YC_SA_JSON_CREDENTIALS or YC_FUNCTION_ID")

    print(f"Selected profile={target}, api_base={api_base}")

    sa_key = json.loads(sa_json_raw)
    sdk = yandexcloud.SDK(service_account_key=sa_key)
    fn_svc = sdk.client(function_service_pb2_grpc.FunctionServiceStub)

    prana_versions = fn_svc.ListVersions(function_service_pb2.ListFunctionsVersionsRequest(function_id=prana_fn_id, page_size=10)).versions
    prana_prev = pick_latest_version(list(prana_versions), prana_fn_id)
    prana_env = dict(prana_prev.environment)

    ydb_endpoint = normalize_ydb_endpoint(
        str(os.environ.get("YDB_ENDPOINT_SECRET") or prana_env.get("YDB_ENDPOINT") or DEFAULT_YDB_ENDPOINT)
    )
    ydb_database = str(os.environ.get("YDB_DATABASE_SECRET") or prana_env.get("YDB_DATABASE") or DEFAULT_YDB_DATABASE).strip()

    creds = ydb.iam.ServiceAccountCredentials.from_content(sa_json_raw)
    upsert_tuya_secrets(ydb_endpoint, ydb_database, creds, api_base, cid, csec)
    print(f"Updated YDB base_secrets (scope=tuya) for profile={target}")

    if str(os.environ.get("RESTART_FUNCTIONS") or "true").lower() == "true":
        smart_ic_fn_id = str(os.environ.get("SMART_IC_FUNCTION_ID") or "").strip() or DEFAULT_SMART_IC_FUNCTION_ID
        rotated_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        targets = [
            ("prana-yandex-bridge", prana_fn_id, "deploy-packages/prana-yandex-bridge-latest.zip", prana_prev),
            ("smart-ic", smart_ic_fn_id, "deploy-packages/smart-ic-latest.zip", None),
        ]
        for name, fn_id, obj_key, cached_prev in targets:
            prev = cached_prev
            if prev is None:
                vers = fn_svc.ListVersions(function_service_pb2.ListFunctionsVersionsRequest(function_id=fn_id, page_size=10)).versions
                prev = pick_latest_version(list(vers), fn_id)
            req = build_create_version_request(fn_id, prev, obj_key, rotated_at)
            op = fn_svc.CreateVersion(req)
            sdk.waiter(op.id)
            print(f"Restarted {name} ({fn_id}) with TUYA_ROTATED_AT={rotated_at}")


if __name__ == "__main__":
    main()
# BUILD_END: bld-20261215T0808Z-4a9c2e10 | scripts/rotate_tuya_project.py | normalize YDB endpoint, disable fail_fast, and log discovery details
