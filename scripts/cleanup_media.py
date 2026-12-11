import argparse
import logging
import signal
from threading import Event

from scripts.process_env import load_private_env


def main():
    parser = argparse.ArgumentParser(
        description="Expire private media and reconcile orphan uploads"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--env-file")
    parser.add_argument("--reservation-id", action="append")
    parser.add_argument("--reservations-only", action="store_true")
    args = parser.parse_args()
    if args.reservation_id and not (args.once and args.reservations_only):
        parser.error("--reservation-id requires --once --reservations-only")
    try:
        load_private_env(args.env_file)
    except ValueError as error:
        parser.error(str(error))
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.services.cleanup import cleanup_once

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.once:
        stats = {}
        cleanup_once(
            SessionLocal,
            reservation_ids=args.reservation_id,
            reservations_only=args.reservations_only,
            stats=stats,
        )
        logging.info("cleanup_batch_completed %s", stats)
        return
    while not stop.is_set():
        try:
            cleanup_once(SessionLocal)
        except Exception:
            logging.error("cleanup_iteration_failed")
        stop.wait(settings.cleanup_interval_seconds)


if __name__ == "__main__":
    main()
