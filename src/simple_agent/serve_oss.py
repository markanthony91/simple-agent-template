"""Start the OSS HTTP service and stop private claims before HTTP shutdown."""

import argparse

from uvicorn import Config, Server

from simple_agent.oss_runtime import app
from simple_agent.services import replica_storage


class RuntimeServer(Server):
    async def shutdown(self, sockets=None):
        if replica_storage.worker_only():
            stop = getattr(app.state, "drain_event", None)
            if stop is not None:
                stop.set()
        await super().shutdown(sockets=sockets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=2024)
    parser.add_argument("--no-access-log", action="store_true")
    args = parser.parse_args()
    RuntimeServer(
        Config(app, host=args.host, port=args.port, access_log=not args.no_access_log)
    ).run()


if __name__ == "__main__":
    main()
