from functools import lru_cache
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from chromadb.errors import ChromaError
from pydantic import BaseModel, ConfigDict, field_validator

from .answers import Answer, compose
from .contracts import BY_ID
from .encoder import InputTooLong, MiniLM
from .privacy import contains_identifier
from .publication import DATA, active_index
from .retrieval import retrieve
from .routing import AMC, route

app = FastAPI(title="Mutual fund FAQ")
# Uvicorn access records include the raw request target. A misplaced question
# in a query string must stay out of logs, including on malformed requests.
logging.getLogger("uvicorn.access").disabled = True
logging.getLogger("uvicorn.asgi").disabled = True


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    question: str
    scheme_id: str | None = None

    @field_validator("question")
    @classmethod
    def accepted_question(cls, value):
        value = value.strip()
        if not value or contains_identifier(value) or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("Invalid question")
        return value

    @field_validator("scheme_id")
    @classmethod
    def known_scheme(cls, value):
        if value is not None and (value not in BY_ID or BY_ID[value].scope != "scheme"):
            raise ValueError("Invalid scheme")
        return value


def invalid_request():
    return JSONResponse(status_code=422, content={"detail": "Please enter a valid scheme question and remove any personal information."},
                        headers={"Cache-Control": "no-store"})


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # FastAPI's default error details can contain rejected values and field names.
    return invalid_request()


@lru_cache(maxsize=1)
def query_encoder():
    return MiniLM(DATA / "models")


@app.post("/ask", response_model=Answer, response_model_exclude_unset=True,
          responses={422: {"description": "Invalid question or scheme"},
                             503: {"description": "Index or retrieval unavailable"}})
def ask(body: AskRequest, request: Request):
    if request.scope.get("query_string"):
        return invalid_request()
    try:
        with active_index(DATA) as index:
            decision = route(body.question, body.scheme_id)
            source_id = decision.scheme_id or AMC
            evidence = None
            if decision.route == "retrieval":
                try:
                    evidence = retrieve(index, query_encoder(), body.question, source_id, decision.subject)
                except InputTooLong:
                    return invalid_request()
                except (OSError, ValueError, ChromaError, RuntimeError):
                    pass  # The pinned manifest still provides a reference for the unavailable answer.
            result = compose(index, decision, evidence)
            return JSONResponse(content=result, headers={"Cache-Control": "no-store"})
    except (OSError, ValueError, ChromaError, RuntimeError):
        return JSONResponse(status_code=503, content={"detail": "The FAQ service is unavailable."},
                            headers={"Cache-Control": "no-store"})


@app.get("/api/readiness", responses={503: {"description": "No usable published index"}})
def readiness():
    try:
        with active_index(DATA) as index:
            return {"ready": True, "build_id": index.build.build_id,
                    "message": "The source index is ready."}
    except (OSError, ValueError, ChromaError, RuntimeError):
        return JSONResponse(status_code=503, content={"ready": False, "message": "A published index is required."})
