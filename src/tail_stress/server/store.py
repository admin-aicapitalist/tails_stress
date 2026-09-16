"""Durable storage for run results.

GCS over its JSON API with httpx, for the same reason as `secrets.py`:
google-cloud-storage pulls google-cloud-core, google-resumable-media, protobuf
and grpcio, which is ~40MB and a compile risk on python:3.12-slim, to do a PUT
and a GET. The ADC provider already mints the bearer token the API wants.

Two design choices worth stating.

**No index object.** An `index.json` would have to be read-modify-written by
every run, and two schedules firing together would race it. Instead each record
carries its index fields as GCS *custom object metadata*, and the listing
endpoint returns that metadata inline — so the index is derived from one list
call, is always consistent, and has no write contention. Custom metadata is
capped at roughly 8 KiB per object, so only scalars go there; never notes or
series.

**Locks use ifGenerationMatch=0**, which is GCS's atomic create-if-absent. An
in-process lock would not do: the service runs up to three instances, so two
scheduler ticks can land in different processes.
"""

import json
import time
import urllib.parse
from typing import Any, Protocol

import httpx

API = "https://storage.googleapis.com/storage/v1"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1"

LIVE_SCHEMA = "tail_stress.live/1"

# Kept small and scalar: GCS caps custom metadata per object.
INDEX_FIELDS = (
    "run_id", "created_utc", "kind", "label", "model", "provider",
    "schema_version", "tokens_total", "error_rate", "ttft_p50_ms",
)


class StoreError(RuntimeError):
    pass


class RunStore(Protocol):
    async def put(self, record: dict[str, Any]) -> None: ...
    async def list(self, limit: int = 200) -> list[dict[str, Any]]: ...
    async def get(self, run_id: str) -> dict[str, Any] | None: ...
    async def acquire(self, name: str, ttl_s: float) -> bool: ...
    async def release(self, name: str) -> None: ...


def index_entry(record: dict[str, Any]) -> dict[str, str]:
    """The scalar subset stored as object metadata and used to build the index."""
    stats = record.get("stats") or {}
    ttft = (stats.get("ttft_ms") or {}).get("p50")
    out = {
        "run_id": record.get("run_id", ""),
        "created_utc": record.get("created_utc", ""),
        "kind": record.get("kind", "live"),
        "label": record.get("label", "") or "",
        "model": (record.get("target") or {}).get("model", "") or "",
        "provider": (record.get("target") or {}).get("provider", "") or "",
        "schema_version": record.get("schema_version", LIVE_SCHEMA),
        "tokens_total": str(
            (stats.get("output_tokens_total") or 0) + (stats.get("prompt_tokens_total") or 0)
        ),
        "error_rate": str(stats.get("error_rate") if stats.get("error_rate") is not None else ""),
        "ttft_p50_ms": str(round(ttft, 1)) if isinstance(ttft, (int, float)) else "",
    }
    return {k: v for k, v in out.items() if k in INDEX_FIELDS}


class MemoryRunStore:
    """Used when no bucket is configured — local dev and the whole test suite."""

    def __init__(self) -> None:
        self._records: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, float] = {}

    async def put(self, record: dict[str, Any]) -> None:
        self._records[record["run_id"]] = record

    async def list(self, limit: int = 200) -> list[dict[str, Any]]:
        entries = [index_entry(r) for r in self._records.values()]
        entries.sort(key=lambda e: e.get("created_utc", ""), reverse=True)
        return entries[:limit]

    async def get(self, run_id: str) -> dict[str, Any] | None:
        return self._records.get(run_id)

    async def acquire(self, name: str, ttl_s: float) -> bool:
        now = time.time()
        held = self._locks.get(name)
        if held is not None and held > now:
            return False
        self._locks[name] = now + ttl_s
        return True

    async def release(self, name: str) -> None:
        self._locks.pop(name, None)


class GcsRunStore:
    def __init__(self, bucket: str, tokens, prefix: str = "runs"):
        self._bucket = bucket
        self._tokens = tokens
        self._prefix = prefix.strip("/")

    async def _headers(self) -> dict[str, str]:
        token = await self._tokens()
        if not token:
            raise StoreError("no credential available for the run store")
        return {"Authorization": f"Bearer {token}"}

    def _object(self, run_id: str) -> str:
        return f"{self._prefix}/{run_id}.json"

    async def put(self, record: dict[str, Any]) -> None:
        name = self._object(record["run_id"])
        meta = {"name": name, "metadata": index_entry(record)}
        # Multipart so the payload and its index metadata land in one atomic write.
        boundary = "tailstress-boundary"
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: application/json\r\n\r\n"
            f"{json.dumps(record)}\r\n"
            f"--{boundary}--"
        )
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            resp = await client.post(
                f"{UPLOAD}/b/{self._bucket}/o?uploadType=multipart",
                content=body.encode(),
                headers={
                    **await self._headers(),
                    "Content-Type": f"multipart/related; boundary={boundary}",
                },
            )
        if resp.status_code not in (200, 201):
            raise StoreError(f"could not write run {record['run_id']} (HTTP {resp.status_code})")

    async def list(self, limit: int = 200) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            resp = await client.get(
                f"{API}/b/{self._bucket}/o",
                params={"prefix": f"{self._prefix}/", "maxResults": limit,
                        "fields": "items(name,metadata,timeCreated)"},
                headers=await self._headers(),
            )
        if resp.status_code != 200:
            raise StoreError(f"could not list runs (HTTP {resp.status_code})")
        items = resp.json().get("items") or []
        entries = [i.get("metadata") or {} for i in items]
        entries = [e for e in entries if e.get("run_id")]
        entries.sort(key=lambda e: e.get("created_utc", ""), reverse=True)
        return entries[:limit]

    async def get(self, run_id: str) -> dict[str, Any] | None:
        obj = urllib.parse.quote(self._object(run_id), safe="")
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            resp = await client.get(
                f"{API}/b/{self._bucket}/o/{obj}", params={"alt": "media"},
                headers=await self._headers(),
            )
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise StoreError(f"could not read run {run_id} (HTTP {resp.status_code})")
        return resp.json()

    async def acquire(self, name: str, ttl_s: float) -> bool:
        """Create-if-absent via ifGenerationMatch=0 — atomic across instances.

        A stale lock is stealable: a process that died mid-run must not wedge a
        schedule forever, so an expired lock is deleted and re-taken.
        """
        obj = f"{self._prefix}/locks/{name}"
        payload = json.dumps({"expires_at": time.time() + ttl_s})
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            headers = await self._headers()
            resp = await client.post(
                f"{UPLOAD}/b/{self._bucket}/o",
                params={"uploadType": "media", "name": obj, "ifGenerationMatch": 0},
                content=payload.encode(),
                headers={**headers, "Content-Type": "application/json"},
            )
            if resp.status_code in (200, 201):
                return True
            if resp.status_code != 412:
                raise StoreError(f"could not take lock {name} (HTTP {resp.status_code})")

            quoted = urllib.parse.quote(obj, safe="")
            existing = await client.get(
                f"{API}/b/{self._bucket}/o/{quoted}", params={"alt": "media"}, headers=headers
            )
            expires = 0.0
            if existing.status_code == 200:
                try:
                    expires = float(existing.json().get("expires_at") or 0)
                except (ValueError, TypeError, AttributeError):
                    expires = 0.0
            if expires > time.time():
                return False
            await client.delete(f"{API}/b/{self._bucket}/o/{quoted}", headers=headers)
            retry = await client.post(
                f"{UPLOAD}/b/{self._bucket}/o",
                params={"uploadType": "media", "name": obj, "ifGenerationMatch": 0},
                content=payload.encode(),
                headers={**headers, "Content-Type": "application/json"},
            )
            return retry.status_code in (200, 201)

    async def release(self, name: str) -> None:
        obj = urllib.parse.quote(f"{self._prefix}/locks/{name}", safe="")
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
            await client.delete(f"{API}/b/{self._bucket}/o/{obj}", headers=await self._headers())


def build_live_record(
    *, run_id: str, params: dict[str, Any], stats: dict[str, Any],
    series: list[dict[str, Any]] | None = None, label: str = "",
    created_utc: str = "", schedule_id: str = "",
) -> dict[str, Any]:
    """A live run in its own schema.

    Deliberately not `tail_stress.summary/1`. A live run is one load point with
    five percentiles and no provenance; a recorded run is a sweep with eleven
    plus moments and SLO attainment. Filing them under one version would let
    someone cite an exploratory number as a measured one.
    """
    return {
        "schema_version": LIVE_SCHEMA,
        "kind": "live",
        "run_id": run_id,
        "created_utc": created_utc,
        "label": label or f"{params.get('model', 'run')} · live",
        "schedule_id": schedule_id,
        "source": {"tool": "tail_stress.driver"},
        "target": {
            "provider": params.get("provider", ""),
            "model": params.get("model", ""),
            "base_url": params.get("base_url", ""),
            "request_format": params.get("request_format", ""),
        },
        "params": params,
        "stats": stats,
        "series": series or [],
        "notes": [
            "Exploratory: produced by the live driver, not GuideLLM. Fewer "
            "percentiles, no provenance, rolling-window rates. Not comparable "
            "with tail_stress.summary/1 recorded runs.",
        ],
    }
