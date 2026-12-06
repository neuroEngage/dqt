"""Frozen cross-module contracts (owner: T0).

Every team codes against these types and ports. Change them only through a
Contract Change Request (docs/ARCHITECTURE.md, section 12).
"""

from dq.contracts.enums import *  # noqa: F403
from dq.contracts.models import *  # noqa: F403
from dq.contracts.ports import *  # noqa: F403

CONTRACTS_VERSION = 1
