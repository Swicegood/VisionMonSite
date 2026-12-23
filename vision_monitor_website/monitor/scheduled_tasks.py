# monitor/scheduled_tasks.py
import asyncio
import os
import json
import base64
from datetime import datetime, timedelta
from contextlib import closing
import re
from django.utils import timezone
from .db_operations import get_db_connection, get_latest_frame
from .redis_operations import connect_redis
from .config import ALERT_QUEUE
import pytz
import logging
from django.db import connection
from asgiref.sync import sync_to_async

logger = logging.getLogger(__name__)

# Define the time periods and cameras with cron-like notation
# Format: "camera_id": [("start_time", "end_time", [days_of_week])]
# Days of week: 0 = Monday, 1 = Tuesday, ..., 6 = Sunday
WINDOWS = {
    "sHlS7ewuGDEd2ef4": [
        ("11:52", "12:00", range(7)),
        ("15:45", "15:55", range(0, 6)),
        ("18:40", "18:45", range(0, 6))
    ],
    "g8rHNVCflWO1ptKN": [
        ("03:33", "04:00", range(7)),
        ("10:30", "11:10", range(0, 6)),
        ("15:30", "15:45", range(7)),
        ("18:15", "18:25", range(7))
    ]
}


LOCAL = pytz.timezone("America/New_York")
KITCHEN = "g8rHNVCflWO1ptKN"
# Admit explicit observations, not generic room descriptions or guesses.
VISIBLE = re.compile(
    r"\b(?:a (?:person|man|woman)|an individual|(?:two|three|several|multiple) "
    r"(?:people|individuals|persons|men|women)) (?:is |are )?"
    r"(?:present|visible|standing|working|walking|seated|sitting|preparing|"
    r"cooking|wearing|bending|in the (?:room|kitchen|foreground|background))\b", re.I)
UNCERTAIN = re.compile(
    r"\b(?:no|not|nobody|without|empty|unoccupied|unclear|possibly|might|"
    r"could|maybe|may|would|if|poster|painting|photograph of|reflection)\b", re.I)


def caption_positive(description):
    for sentence in re.split(r"[.!?;\n]", description or ""):
        match = VISIBLE.search(sentence)
        if match and not UNCERTAIN.search(sentence[:match.end()]):
            return True
    return False


def corroborated(rows):
    first = None
    for recorded, description, data_id in rows:
        if caption_positive(description):
            if first is None:
                first = recorded, data_id
            elif data_id != first[1] and recorded - first[0] >= timedelta(minutes=1):
                return True
    return False


def structured_presence(rows):
    """Use explicit state when available. Abstentions cannot suppress a warning."""
    hits = []
    seen = set()
    for inserted, caption, key, captured, event, state, model in rows:
        if key in seen or event != "kitchen_presence" or model != "Qwen3VL-8B-Instruct-Q8_0-v1":
            continue
        seen.add(key)
        if state == "present" or (state is None and caption_positive(caption)):
            hits.append((captured, inserted))
    return any(abs(a - b) >= timedelta(minutes=1) and abs(x - y) >= timedelta(minutes=1)
               for a, x in hits for b, y in hits)


def evidence(camera, start, end):
    # FrameConsumer can advance timestamp without analyzing another image.
    # db_timestamp is the original local insertion time. Require both in scope.
    conn = get_db_connection()
    if conn is None:
        raise RuntimeError("No database connection")
    with closing(conn), conn.cursor() as cur:
        if camera == KITCHEN and os.getenv("VISION_DECISIONS") == "live":
            cur.execute("""
                SELECT db_timestamp, description, data_id, captured_at, decision_event,
                       decision_state, decision_model FROM visionmon_metadata
                WHERE camera_id = %s AND captured_at >= %s AND captured_at < %s
                  AND db_timestamp >= captured_at AND db_timestamp < %s
                  AND db_timestamp <= captured_at + interval '120 seconds'
                  AND data_id IS NOT NULL ORDER BY db_timestamp
            """, (camera, start, end, end))
            rows = cur.fetchall()
            present = structured_presence(rows)
        else:
            cur.execute("""
                SELECT db_timestamp, description, data_id FROM visionmon_metadata
                WHERE camera_id = %s AND timestamp >= %s AND timestamp < %s
                  AND db_timestamp >= %s AND db_timestamp < %s AND data_id IS NOT NULL
                ORDER BY db_timestamp
            """, (camera, start, end, start, end))
            rows = cur.fetchall()
            present = camera == KITCHEN and corroborated(rows)
        if present:
            return True, None
        if rows:
            cur.execute("SELECT data FROM visionmon_binary_data WHERE id = %s",
                        (rows[-1][2],))
            result = cur.fetchone()
            if result:
                return False, result[0]
        return False, None


# Use one atomic operation across scheduler ticks, restarts and workers.
# Push first so a queue type error cannot mark an unsent alert complete.
ENQUEUE = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('RPUSH', KEYS[2], ARGV[1])
redis.call('SET', KEYS[1], 'queued', 'EX', 172800)
return 1
"""


def check_window(client, camera, now, begin, finish):
    def boundary(hm):
        return LOCAL.localize(datetime.combine(now.date(), datetime.strptime(hm, "%H:%M").time()))

    start, end = boundary(begin), boundary(finish)
    if not start <= now < end:
        return
    key = f"visionmon:noshow:v2:{camera}:{now.date()}:{begin}-{finish}"
    if client.exists(key):
        return
    # Preserve the existing 30-minute webhook grace. A hit covers this
    # window even when the key expires before the last poll.
    if client.get(f"webhook:{camera}"):
        client.set(key, "webhook", ex=172800, nx=True)
        logger.info("No-show %s %s: webhook confirmed", camera, begin)
        return
    # Allow two independent Kitchen samples, but don't let late arrivals
    # erase a missed start. Up_Pujari retains its first scheduled check.
    if camera == KITCHEN and now < start + timedelta(minutes=3):
        return
    if camera == KITCHEN:
        present, frame = evidence(camera, start.replace(tzinfo=None), now.replace(tzinfo=None))
    else:
        present, frame = False, get_latest_frame(camera)
        if not frame:
            return
    if present:
        client.set(key, "descriptions", ex=172800, nx=True)
        logger.info("No-show %s %s: corroborated activity", camera, begin)
        return
    message = f"Presence unconfirmed at {now:%H:%M} Eastern (scheduled {begin}-{finish})."
    if not frame:
        message += " No fresh frame available. Check camera coverage."
    payload = json.dumps(dict(camera_id=camera, check_time=f"{begin}-{finish} local",
                              message=message, frame=base64.b64encode(frame or b"").decode()))
    if client.eval(ENQUEUE, 2, key, ALERT_QUEUE, payload):
        logger.info("No-show %s %s: queued once", camera, begin)


def check_no_shows():
    now = timezone.now().astimezone(LOCAL)
    logger.info("No-show v2 check at %s", now)
    with closing(connect_redis()) as client:
        for camera, periods in WINDOWS.items():
            for begin, finish, days in periods:
                if now.weekday() in days:
                    check_window(client, camera, now, begin, finish)


async def run_no_show_checks():
    while True:
        try:
            check_no_shows()
        except Exception as e:
            logger.error(f"Error in no-show checks: {str(e)}")
        await asyncio.sleep(180)  # Check every 3 minutes

def cleanup_old_entries():
    logger.info('Starting cleanup operation...')
    thirty_days_ago = timezone.now() - timedelta(days=30)
    
    logger.info(f'Will delete entries older than: {thirty_days_ago}')
    
    try:
        with connection.cursor() as cursor:
            logger.info('Executing deletion query...')
            cursor.execute("""
                WITH old_metadata AS (
                    SELECT id, data_id 
                    FROM visionmon_metadata 
                    WHERE timestamp < %s
                ),
                deleted_metadata AS (
                    DELETE FROM visionmon_metadata
                    WHERE id IN (SELECT id FROM old_metadata)
                    RETURNING id
                ),
                deleted_binary_data AS (
                    DELETE FROM visionmon_binary_data
                    WHERE id IN (SELECT data_id FROM old_metadata)
                    RETURNING id
                ),
                old_state_results AS (
                    SELECT id
                    FROM state_result 
                    WHERE timestamp < %s
                ),
                deleted_state_results AS (
                    DELETE FROM state_result
                    WHERE id IN (SELECT id FROM old_state_results)
                    RETURNING id
                )
                SELECT 
                    (SELECT COUNT(*) FROM deleted_metadata) +
                    (SELECT COUNT(*) FROM deleted_binary_data) +
                    (SELECT COUNT(*) FROM deleted_state_results) as total_deleted;
            """, [thirty_days_ago, thirty_days_ago])
            
            deleted_count = cursor.fetchone()[0]
            logger.info(f'Successfully deleted {deleted_count} entries')

    except Exception as e:
        logger.error(f'Error during cleanup: {str(e)}')
        try:
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT pid, state, query_start, query
                    FROM pg_stat_activity
                    WHERE state != 'idle';
                """)
                active_queries = cursor.fetchall()
                logger.info('Active database queries:')
                for query in active_queries:
                    logger.info(f'    PID: {query[0]}, State: {query[1]}, Started: {query[2]}')
                    logger.info(f'    Query: {query[3]}')
        except Exception as db_error:
            logger.error(f"Failed to fetch active queries: {db_error}")
        raise

    logger.info('Cleanup operation completed')

async def run_cleanup_old_entries():
    while True:
        try:
            # Wrap the synchronous cleanup_old_entries in sync_to_async
            await sync_to_async(cleanup_old_entries)()
        except Exception as e:
            logger.error(f"Error in cleanup old entries: {str(e)}")
        await asyncio.sleep(86400)  # Run once a day