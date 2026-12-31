import hashlib
import hmac
import logging
import os
import threading
import time
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# override=True: .env is mounted and may hold a newer DEVICE_IP than the container env
load_dotenv(override=True)

import alerts  # noqa: E402
import tray  # noqa: E402
from feeder import Feeder, WrongNetwork, decode_meal_plan  # noqa: E402  (needs env loaded)

APP_PASSWORD = os.environ["APP_PASSWORD"]
SESSION_SECRET = os.environ["SESSION_SECRET"].encode()
SESSION_DAYS = 30
# Set COOKIE_SECURE=0 only if you open the app over plain http on your LAN
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") != "0"
COOKIE = "feeder_session"

app = FastAPI(docs_url=None, redoc_url=None)
feeder = Feeder()
_failed_logins = []
log = logging.getLogger("uvicorn.error")
# How often to count scheduled feeds even when nobody has the app open (for the refill email)
WATCH_SECONDS = int(os.environ.get("TRAY_WATCH_SECONDS", 300))


def _sign(expires):
    return hmac.new(SESSION_SECRET, str(expires).encode(), hashlib.sha256).hexdigest()


def require_login(request: Request):
    token = request.cookies.get(COOKIE, "")
    expires, _, sig = token.partition(".")
    if not (expires.isdigit() and int(expires) > time.time()
            and hmac.compare_digest(sig, _sign(expires))):
        raise HTTPException(401, "Not logged in")


class Login(BaseModel):
    password: str


class Feed(BaseModel):
    portions: int = Field(ge=1, le=12)


class TrayUpdate(BaseModel):
    open: int | None = Field(None, ge=1, le=tray.COMPARTMENTS)
    filled: list[bool] | None = Field(None, min_length=tray.COMPARTMENTS, max_length=tray.COMPARTMENTS)


class TrayGoto(BaseModel):
    compartment: int = Field(ge=1, le=tray.COMPARTMENTS)


class Meal(BaseModel):
    days: list[str]
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)
    portions: int = Field(ge=1, le=12)
    enabled: bool = True


class Meals(BaseModel):
    meals: list[Meal] = Field(max_length=6)


def _device_call(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(503, f"Feeder unreachable: {e}")


@app.post("/api/login")
def login(body: Login, response: Response):
    now = time.time()
    _failed_logins[:] = [t for t in _failed_logins if now - t < 300]
    if len(_failed_logins) >= 10:
        raise HTTPException(429, "Too many attempts, try again in a few minutes")
    if not hmac.compare_digest(body.password.encode(), APP_PASSWORD.encode()):
        _failed_logins.append(now)
        raise HTTPException(401, "Wrong password")
    expires = int(now + SESSION_DAYS * 86400)
    response.set_cookie(COOKIE, f"{expires}.{_sign(expires)}", max_age=SESSION_DAYS * 86400,
                        httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/status", dependencies=[Depends(require_login)])
def status():
    try:
        s = feeder.status()
        s["tray"] = tray.sync(s["meals"])
    except Exception as e:
        # Feeder unreachable: still show the tray and the last schedule we saw
        log.warning("Feeder status failed: %s", e)
        plan = feeder._last_dps.get(feeder.dp["meal_plan"])
        _sync_tray()
        s = {"online": False, "error": f"Feeder unreachable: {e}",
             "wrong_network": isinstance(e, WrongNetwork),
             "meals": decode_meal_plan(plan) if plan else None,
             "feed_mode": "trigger" if feeder.feed_trigger else "portions",
             "battery": feeder._last_dps.get(feeder.dp["battery"]),
             "job": feeder.job, "dps": feeder._last_dps, "tray": tray.current()}
    alerts.check_soon()
    return s


def _sync_tray():
    # Count scheduled feeds up to now before recording a new one, so they stay in order
    plan = feeder._last_dps.get(feeder.dp["meal_plan"])
    if plan:  # without a plan, syncing would skip past feeds we can't count yet
        tray.sync(decode_meal_plan(plan))


def _watch_tray():
    """Keep the tray up to date with scheduled feeds and send the refill email when due."""
    while True:
        try:
            if feeder.dp["meal_plan"] not in feeder._last_dps:
                feeder.raw_status()  # need the meal plan once; after that the cached one will do
            _sync_tray()
            alerts.check()
        except Exception as e:
            log.warning("Tray check failed: %s", e)
        time.sleep(WATCH_SECONDS)


@app.on_event("startup")
def _start_watch():
    threading.Thread(target=_watch_tray, daemon=True).start()


@app.post("/api/feed", dependencies=[Depends(require_login)])
def feed(body: Feed):
    if feeder.job and feeder.job["running"]:
        raise HTTPException(409, "The tray is turning, wait for it to finish")
    _sync_tray()
    _device_call(feeder.feed, body.portions)
    if feeder.feed_trigger:
        tray.fed(1)
        alerts.check_soon()
    return {"ok": True}


@app.put("/api/tray", dependencies=[Depends(require_login)])
def set_tray(body: TrayUpdate):
    view = tray.update(body.open, body.filled)
    alerts.check_soon()
    return view


@app.post("/api/tray/goto", dependencies=[Depends(require_login)])
def goto(body: TrayGoto):
    _sync_tray()
    steps = tray.steps_to(body.compartment)
    if steps:
        _device_call(feeder.turn, steps, tray.turned)
    return {"steps": steps}


@app.put("/api/meals", dependencies=[Depends(require_login)])
def set_meals(body: Meals):
    _device_call(feeder.set_meals, [m.model_dump() for m in body.meals])
    return {"ok": True}


@app.get("/healthz")
def healthz():
    return {"ok": True}


STATIC = Path(__file__).parent / "static"
if (STATIC / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@app.api_route("/", methods=["GET", "HEAD"])
def index():
    return FileResponse(STATIC / "index.html")
