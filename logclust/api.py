"""FastAPI service: ``uvicorn logclust.api:app``.

Endpoints
---------
GET  /health                 liveness
POST /analyze                {"text": "<raw log>", "method": "robust"} -> summary, incidents, summaries
POST /templates              {"lines": [...], "sim": 0.6} -> mined templates
POST /tracebacks/signature   {"text": "<traceback>"} -> signature and parsed frames
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import __version__
from .analyzer import AnalysisConfig, analyze_lines, incident_context
from .drain import Drain
from .errors import signature, signature_id
from .parser import parse_traceback
from .spikes import SpikeConfig
from .summarizer import OfflineSummarizer

MAX_BYTES = 20 * 1024 * 1024

app = FastAPI(title="logclust", version=__version__,
              description="Log template mining, traceback clustering and error-spike incident detection")


class AnalyzeRequest(BaseModel):
    text: str = Field(..., description="Raw log text (mixed formats allowed)")
    method: str = Field("robust", pattern="^(robust|ewma)$")
    z_threshold: float = Field(4.0, gt=0)
    min_errors: int = Field(3, ge=1)
    window: int = Field(30, ge=3)


class TemplatesRequest(BaseModel):
    lines: List[str]
    sim: float = Field(0.6, gt=0, le=1)
    depth: int = Field(4, ge=3, le=8)


class TracebackRequest(BaseModel):
    text: str
    frames: int = Field(2, ge=0, le=10)


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.post("/analyze")
def analyze(req: AnalyzeRequest):
    if len(req.text.encode("utf-8")) > MAX_BYTES:
        raise HTTPException(413, "log text too large; use the CLI for big files")
    cfg = AnalysisConfig(spike=SpikeConfig(method=req.method, z_threshold=req.z_threshold,
                                           min_errors=req.min_errors, window=req.window,
                                           min_periods=min(10, req.window)),
                         keep_assignments=False)
    result = analyze_lines(req.text.splitlines(), cfg)
    if result.stats.records == 0:
        raise HTTPException(422, "no parseable log records found")
    summ = OfflineSummarizer()
    out = result.summary()
    out["incident_summaries"] = [{"id": i.id, "summary": summ.summarize(incident_context(result, i))}
                                 for i in result.incidents]
    out["latency_by_route"] = result.latency_table().to_dict(orient="records")
    return out


@app.post("/templates")
def templates(req: TemplatesRequest):
    d = Drain(depth=req.depth, sim_threshold=req.sim)
    ids = [d.add(line).cluster_id for line in req.lines if line.strip()]
    return {"assignments": ids,
            "templates": [{"id": c.cluster_id, "template": c.template, "count": c.size} for c in d.templates()]}


@app.post("/tracebacks/signature")
def tb_signature(req: TracebackRequest):
    tb = parse_traceback(req.text)
    if tb is None:
        raise HTTPException(422, "not a Python traceback")
    sig = signature(tb, req.frames)
    return {"signature": sig, "sig_id": signature_id(sig), "exc_type": tb.exc_type,
            "exc_message": tb.exc_message, "chained": tb.chained,
            "frames": [{"file": f, "line": ln, "func": fn} for f, ln, fn in tb.frames]}


def run(host: str = "127.0.0.1", port: int = 8000) -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run(app, host=host, port=port)
