from .finance import get_finance_analytics
from .students import get_students_analytics
from .lms import get_lms_analytics
from .public import get_public_analytics
from .users import get_users_analytics
from .apps import get_apps_analytics
from .operations import get_operations_analytics
from .executive import get_executive_analytics

__all__ = [
    "get_executive_analytics",
    "get_finance_analytics",
    "get_students_analytics",
    "get_lms_analytics",
    "get_public_analytics",
    "get_users_analytics",
    "get_apps_analytics",
    "get_operations_analytics",
]
