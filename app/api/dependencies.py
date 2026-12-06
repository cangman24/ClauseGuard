"""FastAPI dependency providers."""

import hmac

from fastapi import Request

from app.core.exceptions import UnauthorizedError
from app.schemas.chat import ChatRequest
from app.services.container import AppContainer


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def bind_chat_identity(
    request: Request, payload: ChatRequest, container: AppContainer
) -> ChatRequest:
    """Bind travel requests to a server-verified identity."""
    if container.settings.assistant_domain != "travel":
        return payload
    users = container.settings.travel_api_users
    authorization = request.headers.get("authorization", "")
    if users:
        if not authorization.startswith("Bearer "):
            raise UnauthorizedError("需要有效的报销用户凭证。")
        token = authorization.removeprefix("Bearer ")
        for user_id, expected in users.items():
            if expected.get_secret_value() and hmac.compare_digest(
                token, expected.get_secret_value()
            ):
                return payload.model_copy(update={"user_id": user_id})
        raise UnauthorizedError("报销用户凭证无效。")
    host = request.client.host if request.client else ""
    if container.settings.app_env != "production" and (
        host in {"127.0.0.1", "::1"}
        or (container.settings.app_env == "testing" and host == "testclient")
    ):
        return payload.model_copy(update={"user_id": "u_demo"})
    raise UnauthorizedError("请配置报销用户凭证后访问。")
