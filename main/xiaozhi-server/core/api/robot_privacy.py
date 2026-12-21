"""Request privacy shared by the HTTP middleware and robot admission handlers."""

from aiohttp import web

from core.log_privacy import private_logs

PRIVATE_ROBOT = web.RequestKey("private_robot", bool)


def allow_public_logs(request):
    """Only the verified public owner may lift the middleware's default suppression."""
    if isinstance(request, web.Request) and request.get(PRIVATE_ROBOT):
        request[PRIVATE_ROBOT] = False
        private_logs.set(False)  # Restored by the middleware on exit.
