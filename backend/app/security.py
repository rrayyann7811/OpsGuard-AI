from starlette.responses import JSONResponse


class BodyLimit:
    def __init__(self, app, batch_limit, limit=32768):
        self.batch_limit = batch_limit
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PATCH"):
            return await self.app(scope, receive, send)
        limit = self.batch_limit if scope["path"] == "/api/incidents/events/batch" else self.limit
        if scope["path"] in ("/api/integrations/github", "/api/integrations/sentry", "/api/integrations/alertmanager", "/v1/logs", "/v1/metrics"):
            limit = 1024 * 1024
        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if size > limit:
                return await JSONResponse({"detail": "Request body too large"}, status_code=413)(scope, receive, send)
            chunks.append(message)
            if not message.get("more_body", False): break
        async def replay():
            if chunks: return chunks.pop(0)
            return await receive()
        await self.app(scope, replay, send)
