from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.automations import AutomationError
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.skills import SkillError


def assistant_api_error(exc: AutomationError | SessionServiceError | SkillError) -> ApiError:
    statuses = {"http.conflict": 409, "session.archived": 409, "session.readOnly": 403,
                "automation.executionSessionMissing": 409, "automation.notFound": 409,
                "skill.notFound": 404}
    return ApiError(getattr(exc, "status_code", statuses.get(exc.code, 422)), exc.code,
                    field=getattr(exc, "field", None), params=getattr(exc, "params", None))
