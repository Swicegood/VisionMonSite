"""Read-only monitor projection. Never run alert state transitions on a page read."""
import ast
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import redis
from django.db import connection, DatabaseError
from django.http import Http404, HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .config import camera_names, camera_indexes, REDIS_HOST, REDIS_PORT

EASTERN = ZoneInfo("America/New_York")
MAX_AGE = 120
cache = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, socket_timeout=2,
                    socket_connect_timeout=2)
EVENTS = {
    "kitchen_presence": ("People", ("present", "absent", "uncertain")),
    "altar_curtain": ("Curtain", ("open", "closed", "uncertain")),
}


CAMERAS = {camera_indexes[k]: k for k in camera_names}
ACTIVITY = {
    "bustling": "busy", "big religious festival": "festival",
    "religious or spiritual gathering": "gathering", "people eating": "dining",
    "nothing": "quiet", "single person present": "one person",
    "night-time": "night", "door open": "door open",
}


def activity(raw):
    try:
        data = json.loads(raw)
        states = data.get("camera_states", {})
        result = {}
        for index, key in CAMERAS.items():
            name = camera_names[key]
            value = states.get(f"{name} {index}", states.get(name, states.get(key)))
            if isinstance(value, str):
                result[index] = ACTIVITY.get(value.strip().lower().rstrip("."), "uncertain")
        return result
    except (ValueError, AttributeError, TypeError):
        return {}


def stamp(header):
    match = re.search(rb"'timestamp': '([0-9T:.\-]+)'", header)
    try:
        return datetime.fromisoformat(match[1].decode()) if match else None
    except ValueError:
        return None


def age(now, when):
    if not when or when > now:
        return None
    return int((now - when).total_seconds())


def classify(now, capture, row):
    if age(now, capture) not in range(MAX_AGE):
        return "Feed", "stale", None
    if not row:
        return "Analysis", "pending", None
    recorded, inserted, updated, event, state = row
    seconds = age(now, recorded)
    if not recorded or not inserted or inserted < recorded or recorded > capture:
        return "Analysis", "uncertain", None
    if event in EVENTS:
        title, allowed = EVENTS[event]
        if seconds not in range(MAX_AGE) or age(inserted, recorded) not in range(MAX_AGE):
            return title, "stale", seconds
        return title, state if state in allowed else "uncertain", seconds
    if updated == capture and recorded < capture:
        return "Scene", "unchanged", seconds
    if recorded == capture:
        return "Scene", "analyzed", seconds
    return "Analysis", "pending", seconds


@never_cache
@require_GET
def status(request):
    pipe = cache.pipeline(transaction=False)
    for key in camera_names:
        pipe.getrange("camera_frames:" + key, 0, 255)
        pipe.ttl("webhook:" + key)
    try:
        values = pipe.execute()
        with connection.cursor() as cursor:
            # Bound the projection by primary key, even on long-running installations.
            cursor.execute("""
                SELECT DISTINCT ON (camera_id) camera_id, captured_at, db_timestamp,
                       timestamp, decision_event, decision_state
                FROM (SELECT id, camera_id, captured_at, db_timestamp, timestamp,
                             decision_event, decision_state FROM visionmon_metadata
                      ORDER BY id DESC LIMIT 512) recent
                ORDER BY camera_id, id DESC
            """)
            latest = {key: row for key, *row in cursor.fetchall()}
            cursor.execute("""
                SELECT raw_message FROM state_result WHERE timestamp BETWEEN
                    now() - interval '2 minutes' AND now()
                ORDER BY timestamp DESC LIMIT 1
            """)
            row = cursor.fetchone()
            states = activity(row[0]) if row else {}
    except (DatabaseError, redis.RedisError):
        return JsonResponse({"error": "Monitor unavailable"}, status=503)
    now = datetime.now(EASTERN).replace(tzinfo=None)
    feeds = []
    for i, (key, name) in enumerate(camera_names.items()):
        captured = stamp(values[2*i])
        category, state, analyzed = classify(now, captured, latest.get(key))
        fresh = age(now, captured) in range(MAX_AGE)
        feeds.append(dict(name=name, index=camera_indexes[key],
                          activity=states.get(camera_indexes[key]) if fresh else None, category=category, state=state,
                          frame=captured.isoformat() if fresh else None,
                          age=age(now, captured), analyzed=analyzed,
                          sensor=0 < values[2*i+1] <= 1800))
    return JsonResponse({"feeds": feeds, "time": now.strftime("%H:%M:%S")})


@never_cache
@require_GET
def preview(request, index):
    if index not in CAMERAS:
        raise Http404
    key = CAMERAS[index]
    raw = cache.get("camera_frames:" + key)
    if not raw or len(raw) > 16000000:
        raise Http404
    when = stamp(raw[:256])
    now = datetime.now(EASTERN).replace(tzinfo=None)
    if age(now, when) not in range(MAX_AGE) or when.isoformat() != request.GET.get("t"):
        raise Http404
    # FrameGrabber stores the Python representation of a PNG bytes literal.
    prefix, sep, blob = raw.partition(b"'frame': ")
    if not sep or len(prefix) > 256 or not blob.startswith((b"b'", b'b"')):
        raise Http404
    try:
        png = ast.literal_eval(blob[:-1].decode("ascii"))
    except (ValueError, SyntaxError, UnicodeError):
        raise Http404
    if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise Http404
    return HttpResponse(png, content_type="image/png")
