"""Lightweight asyncio L4 round-robin TCP balancer for multiple single-worker Uvicorn ports on Windows."""
from __future__ import annotations

import argparse
import asyncio
import itertools
import socket
import sys


def _set_nodelay(writer: asyncio.StreamWriter) -> None:
    sock = writer.get_extra_info("socket")
    if sock is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(262144)
            if not data:
                break
            writer.write(data)
            if writer.transport.get_write_buffer_size() > 262144:
                await writer.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, RuntimeError):
            pass


async def _handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    backend_cycle: itertools.cycle,
) -> None:
    _set_nodelay(client_writer)
    upstream_writer: asyncio.StreamWriter | None = None
    try:
        port = next(backend_cycle)
        upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", port)
        _set_nodelay(upstream_writer)
        await asyncio.gather(
            _pipe(client_reader, upstream_writer),
            _pipe(upstream_reader, client_writer),
        )
    except OSError as exc:
        if upstream_writer is None:
            sys.stderr.write(f"[tcp_lb] upstream connect error: {exc}\n")
            sys.stderr.flush()
    finally:
        for w in (upstream_writer, client_writer):
            if w is not None and not w.is_closing():
                try:
                    w.close()
                    await w.wait_closed()
                except OSError:
                    pass


async def _serve(listen_host: str, listen_port: int, backends: list[int]) -> None:
    backend_cycle = itertools.cycle(backends)
    server = await asyncio.start_server(
        lambda r, w: _handle_client(r, w, backend_cycle),
        listen_host,
        listen_port,
        backlog=2048,
        reuse_address=True,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Round-robin asyncio L4 TCP balancer.")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--backends", required=True, help="Comma-separated backend ports, e.g. 8011,8012")
    args = parser.parse_args()

    backends = [int(p.strip()) for p in args.backends.split(",") if p.strip()]
    if not backends:
        raise ValueError("No backend ports specified")
    try:
        asyncio.run(_serve(args.listen_host, args.listen_port, backends))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
