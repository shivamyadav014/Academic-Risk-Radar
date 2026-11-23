from contextvars import ContextVar

current_request_ip = ContextVar('current_request_ip', default=None)


class AuditRequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = current_request_ip.set(request.META.get('REMOTE_ADDR') or None)
        try:
            return self.get_response(request)
        finally:
            current_request_ip.reset(token)
