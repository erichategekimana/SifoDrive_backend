from __future__ import annotations

from ..timeframe import TimeWindow


def get_executive_analytics(window: TimeWindow, sections: dict) -> dict:
    fin = sections.get("finance") or {}
    stu = sections.get("students") or {}
    usr = sections.get("users") or {}
    ops = sections.get("operations") or {}

    return {
        "gross_revenue_rwf": fin.get("gross_revenue_rwf", 0),
        "revenue_change_pct": fin.get("revenue_change_pct"),
        "total_users": usr.get("total_users", 0),
        "new_users": usr.get("new_users", 0),
        "new_users_change_pct": usr.get("new_users_change_pct"),
        "total_students": stu.get("total_students", 0),
        "exam_pass_rate": (stu.get("exams") or {}).get("pass_rate", 0.0),
        "certificates_issued": (stu.get("exams") or {}).get("certificates_issued", 0),
        "sms_delivery_rate": (ops.get("sms") or {}).get("delivery_rate", 0.0),
        "alerts_total": (ops.get("audit") or {}).get("alerts_total", 0),
        "health_status": (ops.get("health") or {}).get("status", "UNKNOWN"),
    }
