import asyncio
import logging
import re
from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import Headers

from . import evolution
from .contracts import (
    Ask,
    Feedback,
    Id,
    Label,
    MemoryRecord,
    Policy,
    Problem,
    Uuid,
    compact,
    digest,
    require,
)
from .harness import execute
from .service import Service, Settings


class Access:
    """Authenticate before parsing input; bound chunked requests as well as fixed-length bodies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        match = re.fullmatch(r"Bearer ([^\s]+)", headers.get("authorization", ""))
        actor = scope["app"].state.principals.get(digest(match[1])) if match else None
        error = None
        if not actor:
            error = (401, "身份凭据无效")
        elif scope["path"].startswith("/admin/") and not actor.admin:
            error = (403, "需要管理员身份")
        if not error and scope["method"] == "POST":
            body = bytearray()
            while True:
                chunk = await receive()
                if chunk["type"] == "http.disconnect":
                    return
                if len(body) + len(chunk.get("body", b"")) > 2_000_000:
                    error = (413, "请求体过大")
                    break
                body.extend(chunk.get("body", b""))
                if not chunk.get("more_body"):
                    break
            original_receive = receive
            # The policy API accepts JSON bodies independently of the client's media-type default.
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k.lower() != b"content-type"]
            scope["headers"].append((b"content-type", b"application/json"))

            async def replay():
                nonlocal body
                if body is None:
                    return await original_receive()
                message = {"type": "http.request", "body": bytes(body), "more_body": False}
                body = None
                return message

            receive = replay
        if error:
            return await JSONResponse(
                {"error": error[1]}, status_code=error[0], headers={"Cache-Control": "no-store"}
            )(scope, receive, send)
        scope.setdefault("state", {})["actor"] = actor

        async def no_store(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"cache-control", b"no-store"))
            await send(message)

        await self.app(scope, receive, no_store)


def create_app(service=None, principals=None, worker=True):
    @asynccontextmanager
    async def lifespan(app):
        if service is None:
            config = Settings.load()
            app.state.principals = config.principals()
            svc = Service(config)
        else:
            svc = service
            app.state.principals = principals
        app.state.svc = svc
        stop = Event()

        def work():
            while not stop.wait(15):
                try:
                    evolution.tick(svc)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Feedback worker: %s", type(exc).__name__)

        thread = Thread(target=work, name="luojia-feedback", daemon=True)
        if worker:
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if worker:
                await asyncio.to_thread(thread.join)
            if service is None:
                svc.close()

    api = FastAPI(
        title="LUOJIA Agent Harness", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    api.add_middleware(Access)

    @api.exception_handler(Problem)
    async def domain_error(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"error": "输入字段无效"}, status_code=400)

    @api.exception_handler(Exception)
    async def unavailable(request, exc):
        return JSONResponse({"error": "依赖服务暂不可用"}, status_code=503)

    @api.post("/ask")
    def ask(request: Request, body: Ask):
        return execute(api.state.svc, request.state.actor, body)[1]

    @api.post("/feedback")
    def feedback(request: Request, body: Feedback):
        evolution.observe(api.state.svc, request.state.actor, body)
        return {"saved": True}

    @api.post("/memory")
    def memory(request: Request, body: MemoryRecord):
        actor = request.state.actor
        actor.authorize(body.department)
        allowed = (
            body.type == "preference"
            if body.layer == "semantic"
            else actor.admin and body.type != "preference"
        )
        require(allowed, 403, "无权写入此记忆层")
        api.state.svc.memory.put(actor, body)
        return {"saved": True}

    @api.post("/admin/policies")
    def policies(request: Request, body: Policy):
        request.state.actor.authorize(body.department)
        return {"manifestHash": api.state.svc.facts.publish(body)}

    @api.post("/admin/labels")
    def labels(request: Request, body: Label):
        evolution.label(api.state.svc, request.state.actor, body)
        return {"saved": True}

    @api.get("/admin/trace")
    def trace(request: Request, id: Uuid):
        row = api.state.svc.traces.find_one(
            {"_id": id, "department": {"$in": request.state.actor.departments}}
        )
        require(row, 404, "记录不存在")
        return Response(compact(row), media_type="application/json")

    @api.get("/admin/strategy")
    def strategy(request: Request, department: Id):
        request.state.actor.authorize(department)
        svc = api.state.svc
        match = {"department": department}
        recent = list(svc.traces.find(match).sort("at", -1).limit(500))
        groups = {}
        for t in recent:
            groups.setdefault(t["version"], []).append(t)
        report = {
            "state": svc.releases.find_one({"_id": department}),
            "candidates": list(svc.candidates.find(match).sort("createdAt", -1).limit(20)),
            "versions": {v: evolution.metrics(rows) for v, rows in groups.items()},
        }
        return Response(compact(report), media_type="application/json")

    return api


app = create_app()
