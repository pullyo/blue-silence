"""Cancellation-safe adapter: the Codex process remains a text-only proposer."""
import asyncio

from .codex_sol import Failure


class TerminalCodexProvider:
    """Single-loop, single-in-flight adapter; a canceled call is never reusable.

    The trusted caller constructs and authenticates its CodexTransport before
    use. This wrapper neither authenticates nor makes calls on construction.
    """
    def __init__(self, transport):
        if getattr(transport, '_disabled_code_mode_attested', False) is not True:
            raise Failure('CODEX_TERMINAL_AUTH_REQUIRED')
        self._transport = transport
        self._busy = False
        self._poisoned = False

    async def __call__(self, role, packet):
        if role != 'terminal_step':
            raise Failure('CODEX_TERMINAL_ROLE_INVALID')
        if self._busy or self._poisoned or self._transport.cancelled.is_set():
            raise Failure('CODEX_TERMINAL_PROVIDER_UNAVAILABLE')
        self._busy = True
        job = asyncio.create_task(asyncio.to_thread(self._transport, role, packet))
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            self._poisoned = True
            self._transport.cancelled.set()
            # Drain the native process lifecycle; a second cancellation still
            # leaves the provider poisoned and the cancellation flag sticky.
            try:
                await asyncio.shield(job)
            except Exception:
                pass
            raise
        finally:
            self._busy = False
