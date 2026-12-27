from .providers import (
    get_apps_analytics,
    get_executive_analytics,
    get_finance_analytics,
    get_lms_analytics,
    get_operations_analytics,
    get_public_analytics,
    get_students_analytics,
    get_users_analytics,
)
from .registry import get_registered_sections, register_provider, run_provider
from .timeframe import TimeWindow, resolve_time_window

register_provider("finance", get_finance_analytics)
register_provider("students", get_students_analytics)
register_provider("lms", get_lms_analytics)
register_provider("public", get_public_analytics)
register_provider("users", get_users_analytics)
register_provider("apps", get_apps_analytics)
register_provider("operations", get_operations_analytics)

__all__ = [
    "TimeWindow",
    "resolve_time_window",
    "get_registered_sections",
    "run_provider",
    "get_executive_analytics",
]
