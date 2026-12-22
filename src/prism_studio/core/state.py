"""Objects shared by the whole process."""

from __future__ import annotations

from dataclasses import dataclass

from prism_studio.core.config import Settings
from prism_studio.core.telemetry import Telemetry
from prism_studio.db.engine import Database
from prism_studio.net.outbound import OutboundClient
from prism_studio.security.accounts import LoginThrottle
from prism_studio.security.secrets import Vault


@dataclass
class State:
    settings: Settings
    db: Database
    vault: Vault
    outbound: OutboundClient
    telemetry: Telemetry
    login_by_account: LoginThrottle
    login_by_address: LoginThrottle

    @classmethod
    def build(cls, settings: Settings) -> State:
        return cls(
            settings=settings,
            db=Database(settings),
            vault=Vault(settings.signing_key),
            outbound=OutboundClient(settings),
            telemetry=Telemetry(),
            login_by_account=LoginThrottle(limit=8),
            login_by_address=LoginThrottle(limit=50),
        )

    def close(self) -> None:
        self.outbound.close()
        self.db.dispose()
