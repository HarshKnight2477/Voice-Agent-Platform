"""Every tool the platform provides. Agents only see the ones their version grants."""

from voice_platform.tools.builtin import BUILTIN_TOOLS
from voice_platform.tools.messaging import MESSAGING_TOOLS
from voice_platform.tools.scheduling import SCHEDULING_TOOLS

PLATFORM_TOOLS = (*BUILTIN_TOOLS, *SCHEDULING_TOOLS, *MESSAGING_TOOLS)
