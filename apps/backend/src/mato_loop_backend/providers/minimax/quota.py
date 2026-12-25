import math
import re
from datetime import UTC, datetime

import httpx

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.providers.minimax.models import API_ORIGIN
from mato_loop_backend.providers.quota import QuotaConnection, QuotaSnapshot, QuotaWindow
from mato_loop_backend.security import load_credential, read_credential

_URL = f"{API_ORIGIN}/backend/account/token_plan/remains_percent"


def _windows(data: object) -> list[QuotaWindow]:
    if not isinstance(data, dict) or not isinstance(data.get("model_remains"), list):
        return []
    status = data.get("base_resp")
    if not isinstance(status, dict) or status.get("status_code") != 0:
        return []
    for pool in data["model_remains"]:
        if not isinstance(pool, dict) or pool.get("model_name") != "general":
            continue
        windows = []
        for name, end, seconds in (("interval", "end_time", 18000), ("weekly", "weekly_end_time", 604800)):
            if pool.get(f"current_{name}_status") not in (1, 2):
                continue
            used = pool.get(f"current_{name}_used_percent")
            reset = pool.get(end)
            if not isinstance(used, str) or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?%", used):
                continue
            if type(reset) is not int or reset <= 0 or float(used[:-1]) > 100:
                continue
            windows.append(QuotaWindow(
                remaining_percent=100 - math.ceil(float(used[:-1])),
                reset_at=reset // 1000, window_seconds=seconds,
            ))
        return windows
    return []


async def fetch_minimax_quota(connection: QuotaConnection) -> QuotaSnapshot | None:
    async with AsyncSessionFactory() as db:
        credential = await load_credential(db, connection.credential_id, owner_id=connection.owner_id)
        if (credential is None or credential.kind != "openai-compatible-api-key"
                or QuotaConnection.from_credential(connection.provider_id, credential) != connection):
            return None
        key = read_credential(credential).get("api_key")
        if not key:
            return None
    observed_at = datetime.now(UTC)
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get(_URL, headers={"Authorization": f"Bearer {key}"})
        if not response.is_success:
            return None
        windows = _windows(response.json())
    return QuotaSnapshot(windows=windows, observed_at=observed_at) if windows else None
