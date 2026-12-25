"""Production research service entry point, separate from the API container."""
from __future__ import annotations

import asyncio
import inspect
import signal


async def main():
    from app.db.connection import close_db, init_db
    from app.disclosure import install_log_redaction
    from app.research_jobs import ResearchDispatcher

    install_log_redaction()
    sig = inspect.signature(init_db)
    kwargs = {}
    if "max_size" in sig.parameters:
        kwargs["max_size"] = 6
    await init_db(**kwargs)
    dispatcher = ResearchDispatcher()
    dispatcher.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig_num = getattr(signal, sig_name, None)
        if sig_num is not None:
            try:
                loop.add_signal_handler(sig_num, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass
    try:
        done, _ = await asyncio.wait(
            [dispatcher.task, asyncio.create_task(stop_event.wait())],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in done:
            if t is dispatcher.task and not t.cancelled():
                t.result()
    finally:
        await dispatcher.stop()
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
