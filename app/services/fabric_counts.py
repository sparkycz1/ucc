"""How much each Fabric holds, counted by the database — for lists that only
show the numbers and must not load thousands of devices to get them."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.console import Console
from app.db.models.device import Device, device_has_update


@dataclass(frozen=True)
class FabricCounts:
    consoles: int = 0
    devices: int = 0
    # Consoles with a UniFi OS update plus devices with a firmware one.
    updates: int = 0


async def inventory_counts(
    db: AsyncSession, fabric_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, FabricCounts]:
    """Counts per Fabric, one entry for every id asked about."""
    if not fabric_ids:
        return {}
    in_scope = Console.fabric_id.in_(fabric_ids)
    consoles = {
        fabric_id: (total, updates)
        for fabric_id, total, updates in (
            await db.execute(
                select(
                    Console.fabric_id,
                    func.count(),
                    func.count().filter(Console.os_update_available.is_not(None)),
                )
                .where(in_scope)
                .group_by(Console.fabric_id)
            )
        )
    }
    devices = {
        fabric_id: (total, updates)
        for fabric_id, total, updates in (
            await db.execute(
                select(
                    Console.fabric_id, func.count(), func.count().filter(device_has_update())
                )
                .select_from(Device)
                .join(Console, Device.console_id == Console.id)
                .where(in_scope)
                .group_by(Console.fabric_id)
            )
        )
    }
    none = (0, 0)
    return {
        fabric_id: FabricCounts(
            consoles=consoles.get(fabric_id, none)[0],
            devices=devices.get(fabric_id, none)[0],
            updates=consoles.get(fabric_id, none)[1] + devices.get(fabric_id, none)[1],
        )
        for fabric_id in fabric_ids
    }
