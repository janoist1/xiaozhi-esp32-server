"""Firmware status and on-demand offers for the robot's voice tool (plugins_func/functions/firmware_update.py).

The LLM only informs and hands over: "offer" sets the admin's existing offer-now flag and asks the robot to
poll. The robot then asks its own fixed question and installs only after a spoken yes classified by code
(core/ota/consent.py) or a button press. Signature, version floor, failed-version, battery and busy checks stay
on the robot. Only a device-key verified robot connection with OTA enabled gets the tool; the public demo gets
no tools at all (core/agent_policy.py).
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from core import households as known_devices

OFFER_FEATURE = "mikrobi_ota_offer"  # firmware that asks on demand, not only after power-on
log = logging.getLogger(__name__)


def budapest_hour(now=None):
    """Local hour with the EU DST rule (01:00 UTC, last Sundays of March and October), as the robot computes it."""
    utc = now or datetime.now(timezone.utc)

    def last_sunday(month):
        day = datetime(utc.year, month, 31, 1, tzinfo=timezone.utc)
        return day - timedelta(days=(day.weekday() + 1) % 7)

    summer = last_sunday(3) <= utc < last_sunday(10)
    return (utc + timedelta(hours=2 if summer else 1)).hour


def enabled(conn):
    return getattr(conn, "ota_verified", False) is True and getattr(conn, "ota_store", None) is not None


def _device(conn):
    return known_devices.normalize(getattr(conn, "device_id", None) or "")


def _supports_offer(conn):
    return (getattr(conn, "features", None) or {}).get(OFFER_FEATURE) is True


async def answer(conn, action="status"):
    """Text for the LLM. Reading never changes state; "offer" only flags the existing offer-now path."""
    if not enabled(conn):
        return "Firmware updates are not available on this connection; say so briefly."
    store, device = conn.ota_store, _device(conn)
    try:
        status = await store.workers.run(store.update_status, device)
    except Exception as exc:
        log.warning(f"firmware_update status failed: {type(exc).__name__}")
        return "The update status cannot be read right now; say so briefly."
    running, available = status["running"], status["available"]
    current = f"Running version: {running}." if running else "The running version is not known yet."
    if action != "offer":
        if available:
            return (f"{current} A newer version is available: {available}. "
                    "Tell the user in one sentence. If they asked about updates (not only "
                    "the version), call firmware_update with action=offer next, without "
                    "asking yourself.")
        return f"{current} No newer version is offered for this robot."
    if not available:
        return f"{current} There is no update to install; say so."
    if not 8 <= budapest_hour() < 20:
        # The robot itself offers and installs only between 08:00 and 20:00 (OfferDate in ota_manager.cc).
        return (f"{current} Version {available} is ready, but updates are installed only between 8:00 and "
                "20:00; tell the user to ask again then.")
    if not _supports_offer(conn):
        return (f"{current} Version {available} is ready, but this firmware asks "
                "only right after power-on: tell the user to switch the robot off and "
                "on, then answer \"igen\" to its question.")
    try:
        await store.workers.run(store.offer_now, device)
    except ValueError:
        return f"{current} The update cannot be offered right now; say so briefly."
    except Exception as exc:
        log.warning(f"firmware_update offer failed: {type(exc).__name__}")
        return "The update could not be requested right now; say so briefly."
    try:
        await asyncio.wait_for(conn.websocket.send(json.dumps({"type": "ota", "op": "check"})), timeout=1)
    except Exception as exc:
        # Without the poll the robot would ask at some later check, maybe to an empty room: withdraw.
        log.warning(f"firmware_update poll request failed: {type(exc).__name__}")
        try:
            await store.workers.run(store.cancel_offer_now, device)
        except Exception as cancel_exc:
            log.warning(f"firmware_update offer withdrawal failed: {type(cancel_exc).__name__}")
        return "The update could not be requested right now; say so briefly."
    # The robot asks right after this reply, once the conversation has ended.
    conn.close_after_chat = True
    return (f"Version {available} will be offered now. Say one short sentence "
            "such as \"Rendben, mindjárt megkérdezem.\" and nothing else: the robot "
            "asks its own question, the user answers it with igen, nem or the button.")
