"""Imports every model module so Base.metadata is complete (for Alembic and schema tests)."""

from voice_platform.agent_tests import models as _agent_tests  # noqa: F401
from voice_platform.agents import models as _agents  # noqa: F401
from voice_platform.audit import models as _audit  # noqa: F401
from voice_platform.calls import models as _calls  # noqa: F401
from voice_platform.connections import models as _connections  # noqa: F401
from voice_platform.events import models as _events  # noqa: F401
from voice_platform.identity import models as _identity  # noqa: F401
from voice_platform.infrastructure.db_base import Base
from voice_platform.integrations import models as _integrations  # noqa: F401
from voice_platform.knowledge import models as _knowledge  # noqa: F401
from voice_platform.telephony import models as _telephony  # noqa: F401
from voice_platform.tenancy import models as _tenancy  # noqa: F401
from voice_platform.usage import models as _usage  # noqa: F401

metadata = Base.metadata
