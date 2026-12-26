from datetime import date, timedelta
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from django.db import transaction
from django.db.models import Count, Sum, Q
from django.utils import timezone

from apps.accounts.constants import (
    AccountStatus,
    CommissionServiceType,
    CommissionStatus,
    UserRole,
)
from apps.accounts.models import (
    AgentCommission,
    AgentProfile,
    ServiceCommissionConfig,
    User,
)

logger = logging.getLogger("apps.accounts.services.agent_service")


# Default commission configurations
DEFAULT_COMMISSIONS = [
    {
        "service_type": CommissionServiceType.BOOKING,
        "service_name": "BOOKING",
        "default_client_price_rwf": 2500,
        "commission_fee_rwf": 500,
        "notes": "Driving test booking reservation on Irembo.",
    },
    {
        "service_type": CommissionServiceType.SUBSCRIPTION,
        "service_name": "SUBSCRIPTION",
        "default_client_price_rwf": 15000,
        "commission_fee_rwf": 1000,
        "notes": "Course and curriculum access subscription.",
    },
    {
        "service_type": CommissionServiceType.EXAM_PURCHASE,
        "service_name": "EXAM_PURCHASE",
        "default_client_price_rwf": 2000,
        "commission_fee_rwf": 300,
        "commission_tiers": [
            {"key": "QTY_1_5", "label": "1–5 Exams", "min_qty": 1, "max_qty": 5, "commission_rwf": 300},
            {"key": "QTY_6_10", "label": "6–10 Exams", "min_qty": 6, "max_qty": 10, "commission_rwf": 600},
            {"key": "QTY_11_20", "label": "11–20 Exams", "min_qty": 11, "max_qty": 20, "commission_rwf": 1000},
            {"key": "ENTERPRISE_WEEKLY", "label": "Enterprise (Weekly)", "duration": "WEEKLY", "commission_rwf": 2000},
            {"key": "ENTERPRISE_MONTHLY", "label": "Enterprise (Monthly)", "duration": "MONTHLY", "commission_rwf": 5000},
            {"key": "ENTERPRISE_ANNUAL", "label": "Enterprise (Annual)", "duration": "ANNUAL", "commission_rwf": 25000},
        ],
        "notes": "Mock exam test bundle & Enterprise pass purchase.",
    },
    {
        "service_type": CommissionServiceType.STUDENT_REGISTRATION,
        "service_name": "STUDENT_REGISTRATION",
        "default_client_price_rwf": 25000,
        "commission_fee_rwf": 1000,
        "notes": "Student registration & enrollment service.",
    },
    {
        "service_type": CommissionServiceType.ENTERPRISE_REGISTRATION,
        "service_name": "ENTERPRISE_REGISTRATION",
        "default_client_price_rwf": 0,
        "commission_fee_rwf": 1500,
        "notes": "Enterprise / school / fleet registration.",
    },
    {
        "service_type": CommissionServiceType.LEARNING_FEE,
        "service_name": "LEARNING_FEE",
        "default_client_price_rwf": 25000,
        "commission_fee_rwf": 1500,
        "notes": "Learning and tuition fee payment.",
    },
    {
        "service_type": CommissionServiceType.OTHER,
        "service_name": "OTHER",
        "default_client_price_rwf": 5000,
        "commission_fee_rwf": 500,
        "notes": "Other kiosk client service.",
    },
]


class AgentService:
    """Business service managing Sifo Drive field agents, commissions, and staff operations."""

    @classmethod
    def ensure_default_commission_configs(cls) -> None:
        """Seed or verify default per-service commission rates if missing."""
        for item in DEFAULT_COMMISSIONS:
            config, created = ServiceCommissionConfig.objects.get_or_create(
                service_type=item["service_type"],
                defaults={
                    "service_name": item["service_name"],
                    "default_client_price_rwf": item["default_client_price_rwf"],
                    "commission_fee_rwf": item["commission_fee_rwf"],
                    "commission_tiers": item.get("commission_tiers", []),
                    "notes": item["notes"],
                    "is_active": True,
                },
            )
            if not created and item.get("commission_tiers") and not config.commission_tiers:
                config.commission_tiers = item["commission_tiers"]
                config.save(update_fields=["commission_tiers", "updated_at"])

    @classmethod
    def generate_agent_code(cls) -> str:
        """Generate a clean, unique agent code (e.g. SIFO-AGT-010)."""
        count = AgentProfile.objects.count() + 1
        code = f"SIFO-AGT-{count:03d}"
        while AgentProfile.objects.filter(agent_code=code).exists():
            count += 1
            code = f"SIFO-AGT-{count:03d}"
        return code

    @classmethod
    @transaction.atomic
    def create_agent(
        cls,
        phone_number: str,
        first_name: str,
        last_name: str,
        email: Optional[str] = None,
        password: Optional[str] = None,
        business_name: str = "",
        national_id: str = "",
        district: str = "",
        sector: str = "",
    ) -> User:
        """Create a new User with role=AGENT and an associated AgentProfile."""
        user = User.objects.create(
            phone_number=phone_number.strip(),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            email=email.strip().lower() if email else None,
            role=UserRole.AGENT,
            status=AccountStatus.ACTIVE,
            is_active=True,
            terms_of_service_accepted=True,
            terms_of_service_accepted_at=timezone.now(),
        )
        if password:
            user.set_password(password)
            user.save(update_fields=["password"])

        agent_code = cls.generate_agent_code()
        AgentProfile.objects.create(
            user=user,
            agent_code=agent_code,
            business_name=business_name.strip(),
            national_id_number=national_id.strip(),
            district=district.strip(),
            sector=sector.strip(),
            is_approved=True,
        )
        logger.info("Created Sifo Drive Agent %s (%s)", agent_code, user.phone_number)
        return user

    @classmethod
    def validate_active_agent(cls, agent: User, service_type: Optional[str] = None) -> AgentProfile:
        """Verify agent is active, approved, and permitted to facilitate `service_type`."""
        if not agent or agent.role != UserRole.AGENT:
            raise ValueError("Only verified Sifo Drive agents can perform this action.")
        if not agent.is_active or agent.status != AccountStatus.ACTIVE:
            raise ValueError("Your agent account is suspended or inactive.")
        profile = getattr(agent, "agent_profile", None)
        if not profile:
            raise ValueError("Agent profile is not configured. Please contact System Admin.")
        if not profile.is_approved:
            raise ValueError("Your agent account is awaiting administrator approval.")
        if service_type:
            if not profile.can_provide_service(service_type):
                raise ValueError(f"Your agent account is not permitted to provide {service_type}.")
            if not ServiceCommissionConfig.objects.filter(service_type=service_type, is_active=True).exists():
                raise ValueError(f"Service {service_type} is currently disabled.")
        return profile

    @classmethod
    @transaction.atomic
    def onboard_client_by_agent(
        cls,
        agent: User,
        phone_number: str,
        first_name: str,
        last_name: str,
        role: str = UserRole.GUEST,
        email: Optional[str] = None,
        national_id: Optional[str] = None,
    ) -> User:
        """Register a new student or guest client account facilitated by an agent."""
        if agent.role == UserRole.AGENT:
            cls.validate_active_agent(agent)
        elif agent.role != UserRole.SYSTEM_ADMIN:
            raise ValueError("Only verified Sifo Drive agents or administrators can onboard clients.")

        clean_phone = phone_number.strip()
        existing = User.objects.filter(phone_number=clean_phone).first()
        if existing:
            if agent.role == UserRole.AGENT and existing.created_by_agent_id != agent.id:
                raise ValueError("A user with this phone number is already registered.")
            return existing

        client = User.objects.create(
            phone_number=clean_phone,
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            email=email.strip().lower() if email else None,
            role=role,
            status=AccountStatus.ACTIVE,
            is_active=True,
            created_by_agent=agent if agent.role == UserRole.AGENT else None,
            terms_of_service_accepted=True,
            terms_of_service_accepted_at=timezone.now(),
        )
        if role == UserRole.STUDENT:
            from apps.accounts.models import StudentProfile
            StudentProfile.objects.get_or_create(user=client)
            try:
                from apps.live_classes.services import CohortService
                from apps.payments.models import TuitionConfig
                hold_hours = TuitionConfig.get_active().seat_hold_hours
                CohortService.reserve_seat_in_default_open_cohort(client, hold_hours=hold_hours)
            except Exception as e:
                logger.warning("Could not reserve seat for agent-onboarded student: %s", e)

        try:
            from apps.audit.services import AuditService
            from apps.audit.models.choices import AuditAction
            AuditService.log(
                actor=agent,
                action=AuditAction.USER_CREATED,
                target_type="User",
                target_id=str(client.id),
                details={"role": role, "via": "agent_onboard"},
            )
        except Exception:
            pass

        logger.info("Client %s onboarded by Agent %s", client.phone_number, agent.phone_number)
        return client

    @classmethod
    def get_commission_fee(cls, service_type: str) -> int:
        """Look up the configured commission fee in RWF for a given service."""
        cls.ensure_default_commission_configs()
        config = ServiceCommissionConfig.objects.filter(service_type=service_type, is_active=True).first()
        if config:
            return config.commission_fee_rwf
        return 500  # Fallback standard fee

    @classmethod
    @transaction.atomic
    def record_service_commission(
        cls,
        agent: User,
        client: Optional[User],
        service_type: str,
        service_reference: str = "",
        amount_paid_by_client: Optional[int] = None,
        custom_commission: Optional[int] = None,
        notes: str = "",
        exam_count: int = 1,
        enterprise_duration: str = "",
        client_name: str = "",
        client_phone: str = "",
    ) -> AgentCommission:
        """
        Record an accrued commission for an agent who completed/facilitated a service for a client.
        Calculates commission from ServiceCommissionConfig and updates agent accrued balance.
        """
        profile = cls.validate_active_agent(agent, service_type=service_type)
        # Lock AgentProfile row to prevent concurrent accrual races
        profile = AgentProfile.objects.select_for_update().get(pk=profile.pk)
        clean_ref = (service_reference or "").strip()
        if not clean_ref:
            raise ValueError("A non-empty unique service_reference is required to record a commission.")
        if AgentCommission.objects.filter(
            agent=agent, service_type=service_type, service_reference=clean_ref
        ).exists():
            raise ValueError(f"Commission for reference '{clean_ref}' has already been recorded.")

        config = ServiceCommissionConfig.objects.filter(service_type=service_type, is_active=True).first()
        if not config:
            raise ValueError(f"Service {service_type} is not configured or is currently disabled.")

        client_paid = amount_paid_by_client if amount_paid_by_client is not None else config.default_client_price_rwf
        if custom_commission is not None:
            commission_amount = custom_commission
        elif service_type == CommissionServiceType.EXAM_PURCHASE:
            commission_amount = config.get_commission_for_purchase(
                exam_count=exam_count,
                enterprise_duration=enterprise_duration,
            )
        else:
            commission_amount = config.commission_fee_rwf

        commission = AgentCommission.objects.create(
            agent=agent,
            client=client,
            client_display_name=(client_name or "").strip(),
            client_display_phone=(client_phone or "").strip(),
            service_type=service_type,
            service_reference=clean_ref,
            amount_paid_by_client_rwf=client_paid,
            commission_amount_rwf=commission_amount,
            status=CommissionStatus.ACCRUED,
            notes=notes.strip(),
        )

        from django.db.models import F
        from apps.core.utils import PhoneNumberUtils

        AgentProfile.objects.filter(pk=profile.pk).update(
            total_accrued_rwf=F("total_accrued_rwf") + commission_amount,
            updated_at=timezone.now(),
        )
        profile.refresh_from_db(fields=["total_accrued_rwf", "updated_at"])

        logger.info(
            "Accrued %d RWF commission for Agent %s on service %s (Ref: %s)",
            commission_amount,
            PhoneNumberUtils.obfuscate(agent.phone_number or ""),
            service_type,
            clean_ref,
        )
        return commission

    @classmethod
    def try_record_public_service_commission(
        cls,
        user: Optional[User],
        service_type: str,
        service_reference: str = "",
        client: Optional[User] = None,
        amount_paid_by_client: Optional[int] = None,
        exam_count: int = 1,
        enterprise_duration: str = "",
        client_name: str = "",
        client_phone: str = "",
        notes: str = "",
    ) -> Optional[AgentCommission]:
        """
        Safely award commission if `user` is an authenticated, approved AGENT
        permitted for `service_type`. Never raises on non-agent or duplicate/disabled checks.
        """
        if not user or not getattr(user, "is_authenticated", False):
            return None
        if getattr(user, "role", None) != UserRole.AGENT:
            return None
        try:
            return cls.record_service_commission(
                agent=user,
                client=client,
                service_type=service_type,
                service_reference=service_reference,
                amount_paid_by_client=amount_paid_by_client,
                exam_count=exam_count,
                enterprise_duration=enterprise_duration,
                client_name=client_name,
                client_phone=client_phone,
                notes=notes,
            )
        except Exception as exc:
            logger.warning(
                "Skipped agent commission for %s (%s ref=%s): %s",
                getattr(user, "phone_number", user.id),
                service_type,
                service_reference,
                exc,
            )
            return None

    @classmethod
    @transaction.atomic
    def settle_monthly_payout(
        cls,
        agent: User,
        admin_user: User,
        payout_amount: Optional[int] = None,
        notes: str = "",
    ) -> Tuple[int, int]:
        """
        Settle and mark accrued commissions as PAID_OUT for the 30-day payout cycle.
        Returns (amount_paid, commission_records_count).
        """
        if agent.role != UserRole.AGENT:
            raise ValueError("Target user is not an agent.")

        profile = AgentProfile.objects.select_for_update().filter(user=agent).first()
        if not profile:
            raise ValueError("Agent profile not found.")

        pending_balance = profile.pending_balance_rwf
        if pending_balance <= 0:
            raise ValueError("Agent has no pending commission balance to settle.")

        to_settle = payout_amount if payout_amount is not None else pending_balance
        if to_settle <= 0 or to_settle > pending_balance:
            raise ValueError(f"Invalid payout amount: {to_settle}. Available balance: {pending_balance} RWF.")

        batch_id = f"PAY-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        accrued_items = (
            AgentCommission.objects.select_for_update()
            .filter(agent=agent, status=CommissionStatus.ACCRUED)
            .order_by("created_at")
        )

        settled_so_far = 0
        items_settled_count = 0
        for item in accrued_items:
            if settled_so_far + item.commission_amount_rwf <= to_settle:
                item.status = CommissionStatus.PAID_OUT
                item.paid_out_at = timezone.now()
                item.paid_out_by = admin_user
                item.payout_batch_id = batch_id
                if notes.strip():
                    item.notes = f"{item.notes} | {notes.strip()}".strip(" |")
                item.save(update_fields=["status", "paid_out_at", "paid_out_by", "payout_batch_id", "notes", "updated_at"])
                settled_so_far += item.commission_amount_rwf
                items_settled_count += 1
            else:
                break

        if settled_so_far == 0:
            first_item = accrued_items.first()
            min_amt = first_item.commission_amount_rwf if first_item else pending_balance
            raise ValueError(f"Payout amount must be at least {min_amt} RWF to settle the oldest accrued item.")

        from django.db.models import F
        from apps.core.utils import PhoneNumberUtils

        actual_settled = settled_so_far
        AgentProfile.objects.filter(pk=profile.pk).update(
            total_paid_out_rwf=F("total_paid_out_rwf") + actual_settled,
            last_payout_date=timezone.now().date(),
            updated_at=timezone.now(),
        )

        try:
            from apps.notifications.services import NotificationService
            NotificationService.send_in_app(
                recipient=agent,
                title="Commission Payout Settled",
                message=f"{actual_settled} RWF payout (Batch {batch_id}) has been settled.",
            )
        except Exception:
            pass

        logger.info(
            "Settled monthly payout of %d RWF for Agent %s (Batch %s, Records: %d)",
            actual_settled,
            PhoneNumberUtils.obfuscate(agent.phone_number or ""),
            batch_id,
            items_settled_count,
        )
        return actual_settled, items_settled_count

    @classmethod
    def get_agent_metrics(cls, agent: User) -> Dict[str, Any]:
        """Compute detailed performance, commissions, and 30-day payout timeline for an agent (read-only)."""
        profile = getattr(agent, "agent_profile", None)
        today = timezone.now().date()
        if not profile:
            return {
                "agent_code": "",
                "business_name": "",
                "district": "",
                "sector": "",
                "is_approved": False,
                "allowed_services": list(AgentProfile.DEFAULT_ALLOWED_SERVICES),
                "total_accrued_rwf": 0,
                "total_paid_out_rwf": 0,
                "pending_balance_rwf": 0,
                "last_payout_date": None,
                "next_payout_due_date": str(today + timedelta(days=30)),
                "days_until_payout": 30,
                "total_clients_onboarded": agent.clients_onboarded.count(),
                "total_services_facilitated": 0,
            }
        last_payout = profile.last_payout_date or profile.created_at.date()
        days_since_last_payout = (today - last_payout).days
        next_payout_due_date = last_payout + timedelta(days=30)
        days_until_next_payout = max(0, (next_payout_due_date - today).days)

        clients_count = agent.clients_onboarded.count()
        total_services_count = agent.commissions_earned.count()

        services_breakdown = (
            agent.commissions_earned.values("service_type")
            .annotate(
                count=Count("id"),
                total_commissions=Sum("commission_amount_rwf")
            )
        )

        return {
            "agent_code": profile.agent_code,
            "business_name": profile.business_name,
            "district": profile.district,
            "sector": profile.sector,
            "is_approved": profile.is_approved,
            "allowed_services": profile.get_allowed_services(),
            "total_accrued_rwf": profile.total_accrued_rwf,
            "total_paid_out_rwf": profile.total_paid_out_rwf,
            "pending_balance_rwf": profile.pending_balance_rwf,
            "last_payout_date": profile.last_payout_date,
            "next_payout_due_date": next_payout_due_date,
            "days_since_last_payout": days_since_last_payout,
            "days_until_next_payout": days_until_next_payout,
            "days_until_payout": days_until_next_payout,
            "is_payout_due": days_since_last_payout >= 30 and profile.pending_balance_rwf > 0,
            "clients_onboarded_count": clients_count,
            "total_clients_onboarded": clients_count,
            "total_services_count": total_services_count,
            "total_services_facilitated": total_services_count,
            "services_breakdown": list(services_breakdown),
        }

    @classmethod
    def get_staff_overview_metrics(cls) -> Dict[str, Any]:
        """Compute platform-wide metrics for the Agents & Staff console."""
        staff_qs = User.objects.filter(
            role__in=[
                UserRole.AGENT,
                UserRole.TUTOR,
                UserRole.TRAINING_ADMIN,
                UserRole.BOARD_REVIEWER,
                UserRole.ENTERPRISE_ADMIN,
                UserRole.SYSTEM_ADMIN,
            ]
        )
        staff_agg = staff_qs.aggregate(
            total_staff=Count("id"),
            total_agents=Count("id", filter=Q(role=UserRole.AGENT)),
            total_tutors=Count("id", filter=Q(role=UserRole.TUTOR)),
            total_training_admins=Count("id", filter=Q(role=UserRole.TRAINING_ADMIN)),
            total_board_reviewers=Count("id", filter=Q(role=UserRole.BOARD_REVIEWER)),
            total_enterprise_admins=Count("id", filter=Q(role=UserRole.ENTERPRISE_ADMIN)),
        )
        total_staff = staff_agg["total_staff"] or 0
        total_agents = staff_agg["total_agents"] or 0
        total_tutors = staff_agg["total_tutors"] or 0
        total_training_admins = staff_agg["total_training_admins"] or 0
        total_board_reviewers = staff_agg["total_board_reviewers"] or 0
        total_enterprise_admins = staff_agg["total_enterprise_admins"] or 0

        commissions_agg = AgentCommission.objects.aggregate(
            total_accrued=Sum("commission_amount_rwf"),
            total_paid_out=Sum(
                "commission_amount_rwf",
                filter=Q(status=CommissionStatus.PAID_OUT)
            ),
            total_unpaid=Sum(
                "commission_amount_rwf",
                filter=Q(status=CommissionStatus.ACCRUED)
            ),
        )

        return {
            "total_staff": total_staff,
            "total_agents": total_agents,
            "total_tutors": total_tutors,
            "total_training_admins": total_training_admins,
            "total_board_reviewers": total_board_reviewers,
            "total_enterprise_admins": total_enterprise_admins,
            "total_commissions_generated_rwf": commissions_agg["total_accrued"] or 0,
            "total_commissions_paid_out_rwf": commissions_agg["total_paid_out"] or 0,
            "total_unpaid_commission_balance_rwf": commissions_agg["total_unpaid"] or 0,
        }
