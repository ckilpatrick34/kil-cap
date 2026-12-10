"""HTTP routes for the pod fund.  Paper only: these move pretend money inside this machine and nothing else.
State-changing routes sit behind the app's X-Kil-Token, host and origin guard like every other POST."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .engine import OrderError, PodFund

WEB = Path(__file__).resolve().parent.parent / "web"


class OrderIn(BaseModel):
    pod: str = Field(max_length=20)
    sym: str = Field(max_length=12)
    side: str = Field(max_length=4)
    qty: float = Field(ge=0, le=1e8)
    type: str = Field(default="Market", max_length=6)
    limit: float = Field(default=0, ge=0, le=1e9)
    note: str = Field(default="", max_length=200)
    idea: Optional[int] = None


class CapitalIn(BaseModel):
    pod: str = Field(max_length=20)
    amount: float = Field(ge=0, le=1e9)


class PodIn(BaseModel):
    pod: str = Field(max_length=20)


class IdIn(BaseModel):
    id: int


class IdeaIn(BaseModel):
    sym: str = Field(max_length=12)
    dir: str = Field(max_length=5)
    pod: str = Field(max_length=20)
    title: str = Field(default="", max_length=160)
    thesis: str = Field(default="", max_length=600)
    variant: str = Field(default="", max_length=600)
    catalyst: str = Field(default="", max_length=200)
    cdate: str = Field(default="", max_length=10)
    target: float = Field(gt=0, le=1e9)
    stop: float = Field(gt=0, le=1e9)
    conv: int = Field(default=3, ge=1, le=5)


class StrategyIn(BaseModel):
    id: str = Field(max_length=20)
    on: bool


class IdeaActIn(BaseModel):
    id: int
    action: str = Field(max_length=10)
    lesson: str = Field(default="", max_length=300)


class RestrictIn(BaseModel):
    sym: str = Field(max_length=12)
    reason: str = Field(default="", max_length=200)


class MnpiIn(BaseModel):
    sym: str = Field(max_length=12)
    src: str = Field(max_length=120)
    what: str = Field(max_length=400)


def register(app, fund: PodFund, token: str, audit=None, autorefresh: bool = False):
    app.state.pods = fund
    if autorefresh:      # keep marking the book while the page is closed: stops, queued orders and the daily record
        import threading
        import time

        def loop():
            while True:
                time.sleep(60)
                try:
                    app.state.pods.refresh()
                except Exception:
                    pass
        threading.Thread(target=loop, name="kil-pods", daemon=True).start()

    def run(action: str, detail: dict, fn):
        try:
            out = fn()
        except OrderError as e:
            raise HTTPException(400, str(e))
        if audit:
            audit("pods." + action, "carson", {**detail, "paper_only": True}, "ok")
        return out if out is not None else {"ok": True}

    @app.get("/pods", response_class=HTMLResponse)
    def pods_page():
        return (WEB / "pods.html").read_text().replace("__KIL_TOKEN__", token)

    @app.get("/api/pods")
    def pods_state():
        return app.state.pods.snapshot()

    @app.get("/api/pods/report")
    def pods_report():
        return {"markdown": app.state.pods.report()}

    @app.post("/api/pods/check")
    def pods_check(o: OrderIn):
        return app.state.pods.preview(o.model_dump())

    @app.post("/api/pods/trade")
    def pods_trade(o: OrderIn):
        return run("trade", o.model_dump(), lambda: app.state.pods.submit(o.model_dump()))

    @app.post("/api/pods/cancel")
    def pods_cancel(b: IdIn):
        return run("cancel", {"id": b.id}, lambda: app.state.pods.cancel(b.id))

    @app.post("/api/pods/capital")
    def pods_capital(b: CapitalIn):
        return run("capital", b.model_dump(), lambda: app.state.pods.set_capital(b.pod, b.amount))

    @app.post("/api/pods/reinstate")
    def pods_reinstate(b: PodIn):
        return run("reinstate", b.model_dump(), lambda: app.state.pods.reinstate(b.pod))

    @app.post("/api/pods/idea")
    def pods_idea(b: IdeaIn):
        return run("idea", {"sym": b.sym, "pod": b.pod}, lambda: app.state.pods.add_idea(b.model_dump()))

    @app.post("/api/pods/idea/act")
    def pods_idea_act(b: IdeaActIn):
        return run("idea." + b.action, {"id": b.id}, lambda: app.state.pods.idea_action(b.id, b.action, b.lesson))

    @app.post("/api/pods/strategy")
    def pods_strategy(b: StrategyIn):
        return run("strategy", b.model_dump(), lambda: app.state.pods.set_strategy(b.id, b.on))

    @app.post("/api/pods/allocate")
    def pods_allocate():
        return run("allocate", {}, lambda: app.state.pods.apply_allocation())

    @app.post("/api/pods/restrict")
    def pods_restrict(b: RestrictIn):
        return run("restrict", b.model_dump(), lambda: app.state.pods.restrict(b.sym, b.reason))

    @app.post("/api/pods/unrestrict")
    def pods_unrestrict(b: RestrictIn):
        return run("unrestrict", {"sym": b.sym}, lambda: app.state.pods.unrestrict(b.sym))

    @app.post("/api/pods/mnpi")
    def pods_mnpi(b: MnpiIn):
        return run("mnpi", {"sym": b.sym}, lambda: app.state.pods.log_mnpi(b.sym, b.src, b.what))

    @app.post("/api/pods/refresh")
    def pods_refresh():
        app.state.pods.refresh(force=True)
        return app.state.pods.snapshot()

    @app.post("/api/pods/reset")
    def pods_reset():
        return run("reset", {}, lambda: app.state.pods.reset())
