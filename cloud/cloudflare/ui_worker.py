"""Static frontend host for PROFITRA on Cloudflare Workers free plan."""

from __future__ import annotations

from workers import WorkerEntrypoint


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return await self.env.ASSETS.fetch(request)
