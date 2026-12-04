import asyncio
import logging
from datetime import datetime, timezone
from http import HTTPStatus
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


log = logging.getLogger("uvicorn.error")


def now():
    return datetime.now(timezone.utc)


def uid():
    return str(uuid4())


class Problem(Exception):
    def __init__(self, status, detail, code=None):
        self.status = status
        self.detail = detail
        self.code = code


def app_for(name):
    app = FastAPI(title=name, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def log_request(request, call_next):
        response = await call_next(request)
        log.info("%s %s %s → %s", name, request.method, request.url.path, response.status_code)
        return response

    @app.exception_handler(Problem)
    @app.exception_handler(HTTPException)
    @app.exception_handler(RequestValidationError)
    @app.exception_handler(Exception)
    async def problem_response(request: Request, error):
        if isinstance(error, Problem):
            status, detail = error.status, error.detail
        elif isinstance(error, HTTPException):
            status, detail = error.status_code, str(error.detail)
        elif isinstance(error, RequestValidationError):
            status = 400
            detail = "; ".join(
                ".".join(map(str, item["loc"])) + ": " + item["msg"]
                for item in error.errors()
            )
        else:
            status, detail = 500, "Внутренняя ошибка сервиса"
            log.error("%s: внутренняя ошибка", name, exc_info=error)
        code = getattr(error, "code", None)
        return JSONResponse(
            dict(type=f"https://api.partsflow.ru/errors/{code}" if code else "about:blank",
                 title=HTTPStatus(status).phrase, status=status,
                 detail=detail, instance=request.url.path),
            status_code=status, media_type="application/problem+json",
            headers=getattr(error, "headers", None),
        )

    return app


class Idempotency:
    def __init__(self):
        self.records = {}

    def get(self, key: UUID, body: BaseModel):
        if key in self.records:
            original, response = self.records[key]
            if original != body:
                raise Problem(409, "Этот Idempotency-Key уже связан с другим запросом")
            return response.copy()
        return None

    def save(self, key: UUID, body: BaseModel, response: dict):
        self.records[key] = (body, response.copy())


class Broker:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.subscribers = {}
        self.failed = []

    def subscribe(self, topic, event_type, handler):
        self.subscribers.setdefault((topic, event_type), []).append((handler, set()))

    def publish(self, topic, event_type, payload):
        envelope = dict(eventId=uid(), eventType=event_type, schemaVersion=1,
                        occurredAt=now().isoformat(), payload=payload)
        self.queue.put_nowait((topic, envelope))
        log.info("%s: %s (%s)", topic, event_type, envelope["eventId"])

    async def run(self):
        while True:
            topic, event = await self.queue.get()
            try:
                for handler, processed in self.subscribers.get((topic, event["eventType"]), []):
                    event_id = event["eventId"]
                    if event_id in processed:
                        continue
                    for attempt in range(3):
                        try:
                            await handler(event["payload"])
                            processed.add(event_id)
                            break
                        except Exception:
                            log.exception("Обработка %s, попытка %s", event_id, attempt + 1)
                            await asyncio.sleep(0.05)
                    else:
                        self.failed.append((handler.__qualname__, event))
            finally:
                self.queue.task_done()


class ServiceClient:
    def __init__(self):
        self.apps = {}

    async def request(self, service, method, path, **kwargs):
        transport = httpx.ASGITransport(app=self.apps[service], raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{service}") as client:
            return await client.request(method, path, **kwargs)

    async def call(self, service, method, path, **kwargs):
        response = await self.request(service, method, path, **kwargs)
        if response.is_error:
            body = response.json()
            code = body["type"].rsplit("/", 1)[-1] if body["type"] != "about:blank" else None
            raise Problem(response.status_code, body["detail"], code)
        return response.json() if response.content else None
