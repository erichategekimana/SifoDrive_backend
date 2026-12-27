from datetime import date, datetime
import logging
from typing import Optional, Union

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError as ValidationException

from apps.accounts.models import User
from apps.audit.services import AuditService
from apps.booking.models import (
    BookingApplication,
    BookingState,
    CategoryPrice,
    KicukiroWorkingSite,
    LicenseCategory,
    PartnerTeacher,
    RwandaDistrict,
)
from apps.core.exceptions import (
    BookingNotFoundException,
    InvalidBookingStateTransitionException,
    PermissionDeniedException,
)
from apps.core.utils import PhoneNumberUtils
from apps.notifications.models import NotificationPriority
from apps.notifications.services import NotificationService

logger = logging.getLogger("apps.booking.services.booking_service")


class BookingService:
    """Core domain service for handling driving test booking applications."""

    @classmethod
    @transaction.atomic
    def apply_for_booking(
        cls,
        applicant: User,
        first_name: str,
        last_name: str,
        phone_number: str,
        national_id: Optional[str] = None,
        date_of_birth: Optional[Union[date, str]] = None,
        license_category: Optional[str] = None,
        provisional_license_number: Optional[str] = None,
        preferred_district: Optional[str] = None,
        testing_center: Optional[str] = None,
        working_site: Optional[str] = None,
        teacher_name: Optional[str] = None,
        partner_teacher_id: Optional[str] = None,
        request=None,
    ) -> BookingApplication:
        """
        Submit a new booking application to the system admin queue.
        Validates district site requirements, age, NID, and records category price.
        """
        # 1. Clean and normalize phone number
        normalized_phone = PhoneNumberUtils.normalize(phone_number, default_region="RW")
        if not normalized_phone:
            raise ValidationException(
                {"phone_number": f"Invalid Rwandan phone number format: {phone_number}. Enter a valid phone number (e.g. +250788123456)."}
            )

        # 2. Validate National ID format (16 digits in Rwanda if provided)
        clean_nid = national_id.strip() if national_id else None
        if clean_nid and not (clean_nid.isdigit() and len(clean_nid) == 16):
            raise ValidationException(
                {"national_id": "National ID must be exactly 16 numeric digits."}
            )

        # 3. Parse date of birth & check minimum age (18 years) if provided
        dob = date_of_birth
        if dob:
            if isinstance(dob, str):
                try:
                    dob = datetime.strptime(dob, "%Y-%m-%d").date()
                except ValueError:
                    raise ValidationException(
                        {"date_of_birth": "Invalid date of birth format. Use YYYY-MM-DD."}
                    )

            today = date.today()
            age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
            if age < 18:
                raise ValidationException(
                    {"date_of_birth": "Applicant must be at least 18 years old to apply for a driving test."}
                )

        # 4. Validate License Category (optional)
        clean_category = None
        if license_category:
            clean_category = license_category.strip().upper()
            if clean_category not in LicenseCategory.values:
                raise ValidationException(
                    {"license_category": f"Allowed categories are: {list(LicenseCategory.values)}"}
                )

        # 5. Validate Preferred District (optional)
        clean_district = None
        if preferred_district:
            clean_district = preferred_district.strip().upper()
            if clean_district not in RwandaDistrict.values:
                raise ValidationException(
                    {"preferred_district": "Must be a recognized Rwandan district."}
                )

        # 6. Validate Kicukiro Working Site Requirement
        site_val = None
        if clean_district == RwandaDistrict.KICUKIRO:
            if not working_site:
                raise ValidationException(
                    {
                        "working_site": (
                            "For Kicukiro district, selecting a working site is required. "
                            "Choose either 'BUSANZA AUTOMATED CENTER' or 'BUSANZA SITE (KIC)'."
                        )
                    }
                )
            clean_site = working_site.strip().upper()
            valid_sites = {s.upper(): s for s in KicukiroWorkingSite.values}
            if clean_site not in valid_sites:
                raise ValidationException(
                    {"working_site": f"Must be one of: {list(KicukiroWorkingSite.values)}"}
                )
            site_val = valid_sites[clean_site]
        elif working_site:
            site_val = working_site.strip()

        # 7. Validate Partner Teacher if provided
        partner_teacher = None
        if partner_teacher_id:
            try:
                partner_teacher = PartnerTeacher.objects.get(id=partner_teacher_id, is_active=True)
            except (PartnerTeacher.DoesNotExist, ValueError):
                raise ValidationException(
                    {"partner_teacher_id": "The selected partner teacher was not found or is inactive."}
                )

        # 8. Determine category price snapshot
        price_rwf = CategoryPrice.get_price_for_category(clean_category) if clean_category else 0

        # 9. Instantiate and encrypt NID
        booking = BookingApplication(
            applicant=applicant,
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            phone_number=normalized_phone,
            date_of_birth=dob,
            license_category=clean_category,
            provisional_license_number=provisional_license_number.strip() if provisional_license_number else None,
            preferred_district=clean_district,
            testing_center=testing_center.strip() if testing_center else None,
            working_site=site_val,
            partner_teacher=partner_teacher,
            teacher_name=teacher_name.strip() if teacher_name else None,
            price_rwf=price_rwf,
            state=BookingState.PENDING,
        )
        if clean_nid:
            booking.set_national_id(clean_nid)
        booking.save()

        # 10. Audit Logging (Law No 058/2021)
        AuditService.log_booking_created(
            booking=booking,
            user=applicant,
            request=request,
        )
        AuditService.log_nid_write(
            writing_user=applicant,
            target_user=applicant,
            request=request,
        )

        # 11. Send Automated Confirmation SMS (non-blocking, respects template toggle)
        try:
            from apps.notifications.models import NotificationType

            applicant_name = (
                f"{booking.first_name} {booking.last_name}".strip()
                or applicant.get_full_name()
                or applicant.phone_number
            )
            service_label = (
                f"Irembo ({booking.get_license_category_display()})"
                if booking.license_category
                else "Sifo Drive Service"
            )
            NotificationService.trigger_automated_sms(
                notification_type=NotificationType.SERVICE_BOOKED,
                phone_number=booking.phone_number or applicant.phone_number,
                recipient=applicant,
                context={
                    "name": applicant_name,
                    "service_name": service_label,
                    "reference": booking.ticket_number,
                    "application_number": booking.ticket_number,
                },
                action_url="/irembo/queue",
            )
        except Exception as exc:
            logger.warning("Notification dispatch failed for booking %s: %s", booking.ticket_number, exc)

        logger.info("Booking application created: %s for user %s", booking.ticket_number, applicant.id)
        return booking

    @classmethod
    @transaction.atomic
    def assign_agent(
        cls,
        booking_id: str,
        agent: User,
        request=None,
    ) -> BookingApplication:
        """Assign system admin or agent to actively process the booking."""
        try:
            booking = BookingApplication.objects.select_for_update().get(id=booking_id)
        except BookingApplication.DoesNotExist:
            raise BookingNotFoundException(f"Booking {booking_id} not found.")

        if booking.state in (BookingState.COMPLETED, BookingState.CANCELLED):
            raise InvalidBookingStateTransitionException(
                f"Cannot assign agent to booking in {booking.state} state."
            )

        booking.assigned_agent = agent
        booking.state = BookingState.PROCESSING
        booking.save(update_fields=["assigned_agent", "state", "updated_at"])

        AuditService.log_booking_locked(
            booking=booking,
            agent=agent,
            request=request,
        )

        # Notify assigned agent via SMS (non-blocking)
        try:
            if agent.phone_number:
                agent_name = agent.get_full_name() or agent.phone_number
                applicant_name = booking.full_name or "Applicant"
                NotificationService.trigger_automated_sms(
                    notification_type="BOOKING_ASSIGNED",
                    phone_number=agent.phone_number,
                    recipient=agent,
                    context={
                        "name": agent_name,
                        "reference": booking.ticket_number,
                        "service_name": f"Irembo booking ({applicant_name})",
                    },
                    action_url="/agent",
                )
        except Exception as exc:
            logger.warning("Failed to notify agent %s for booking %s: %s", agent.id, booking.ticket_number, exc)

        return booking

    @classmethod
    @transaction.atomic
    def complete_booking(
        cls,
        booking_id: str,
        agent: User,
        irembo_billing_number: str,
        test_date: Optional[Union[date, str]] = None,
        test_time: Optional[Union[datetime, str]] = None,
        venue: str = "",
        confirmation_pdf=None,
        agent_notes: str = "",
        irembo_application_number: str = "",
        request=None,
    ) -> BookingApplication:
        """
        Mark booking application COMPLETED and attach the Irembo billing number.
        Sends an automated notification to the applicant with the booking results.
        """
        try:
            booking = BookingApplication.objects.select_for_update().get(id=booking_id)
        except BookingApplication.DoesNotExist:
            raise BookingNotFoundException(f"Booking {booking_id} not found.")

        if not irembo_billing_number or not irembo_billing_number.strip():
            raise ValidationException(
                {"irembo_billing_number": "Irembo billing number is required to complete the booking."}
            )

        # Parse test date if provided
        parsed_date = test_date
        if isinstance(test_date, str) and test_date.strip():
            try:
                parsed_date = datetime.strptime(test_date.strip(), "%Y-%m-%d").date()
            except ValueError:
                raise ValidationException(
                    {"confirmed_test_date": "Invalid test_date format. Use YYYY-MM-DD."}
                )

        booking.state = BookingState.COMPLETED
        booking.irembo_billing_number = irembo_billing_number.strip()
        if irembo_application_number:
            booking.irembo_application_number = irembo_application_number.strip()
        if parsed_date:
            booking.confirmed_test_date = parsed_date
        if test_time:
            booking.confirmed_test_time = test_time
        if venue:
            booking.confirmed_venue = venue.strip()
        if confirmation_pdf:
            booking.confirmation_pdf = confirmation_pdf
        if agent_notes:
            booking.agent_notes = agent_notes.strip()
        booking.completed_at = timezone.now()
        booking.save()

        # Audit Logging
        AuditService.log_booking_confirmed(
            booking=booking,
            agent=agent,
            application_number=booking.irembo_billing_number,
            request=request,
        )

        # Dispatch confirmation notification (SMS + In-App)
        test_date_str = str(booking.confirmed_test_date) if booking.confirmed_test_date else "To be announced"
        venue_str = booking.confirmed_venue or booking.testing_center or booking.working_site or booking.preferred_district or "N/A"
        try:
            NotificationService.send_irembo_booking_confirmed(
                user=booking.applicant,
                test_date=test_date_str,
                test_center=venue_str,
                irembo_ref=booking.irembo_billing_number,
            )
        except Exception as exc:
            logger.warning("Failed to send completion notification for %s: %s", booking.ticket_number, exc)

        # Accrue BOOKING commission for the assigned agent (or completing agent),
        # whether completed by the agent or an admin. Guard against self-commission.
        commission_agent = booking.assigned_agent or agent
        if getattr(commission_agent, "role", None) == "AGENT":
            if commission_agent.id == booking.applicant_id:
                logger.info(
                    "Skipping BOOKING commission on %s: agent %s is also the applicant.",
                    booking.ticket_number,
                    commission_agent.id,
                )
            else:
                try:
                    from apps.accounts.services import AgentService
                    from apps.accounts.constants import CommissionServiceType

                    AgentService.record_service_commission(
                        agent=commission_agent,
                        client=booking.applicant,
                        service_type=CommissionServiceType.BOOKING,
                        service_reference=booking.ticket_number,
                        amount_paid_by_client=booking.price_rwf or None,
                        notes=f"Irembo booking {booking.ticket_number} completed",
                    )
                except ValueError as exc:
                    logger.info(
                        "BOOKING commission not recorded for %s: %s",
                        booking.ticket_number,
                        exc,
                    )
                except Exception as exc:
                    logger.warning(
                        "Unexpected error recording BOOKING commission for %s: %s",
                        booking.ticket_number,
                        exc,
                    )

        logger.info("Booking %s marked COMPLETED by agent %s", booking.ticket_number, agent.id)
        return booking

    @classmethod
    @transaction.atomic
    def mark_slots_unavailable(
        cls,
        booking_id: str,
        agent: User,
        agent_notes: str = "",
        request=None,
    ) -> BookingApplication:
        """Mark booking as slots unavailable while retaining applicant in the automated queue."""
        try:
            booking = BookingApplication.objects.select_for_update().get(id=booking_id)
        except BookingApplication.DoesNotExist:
            raise BookingNotFoundException(f"Booking {booking_id} not found.")

        old_state = booking.state
        booking.state = BookingState.SLOTS_UNAVAILABLE
        if agent_notes:
            booking.agent_notes = agent_notes.strip()
        booking.save(update_fields=["state", "agent_notes", "updated_at"])

        AuditService.log_booking_state_changed(
            booking=booking,
            from_state=old_state,
            to_state=BookingState.SLOTS_UNAVAILABLE,
            performed_by=agent,
            reason=agent_notes or "Slots currently unavailable on Irembo",
            request=request,
        )

        try:
            from apps.notifications.models import NotificationType

            NotificationService.send_notification(
                recipient=booking.applicant,
                notification_type=NotificationType.BOOKING_SLOTS_EXHAUSTED,
                channel="SMS",
                priority=NotificationPriority.NORMAL,
                context={"ticket_number": booking.ticket_number},
            )
        except Exception as exc:
            logger.warning("Failed to dispatch slots exhausted alert: %s", exc)

        return booking

    @classmethod
    @transaction.atomic
    def cancel_booking(
        cls,
        booking_id: str,
        user: User,
        reason: str = "",
        request=None,
    ) -> BookingApplication:
        """Cancel a pending or processing booking application."""
        try:
            booking = BookingApplication.objects.select_for_update().get(id=booking_id)
        except BookingApplication.DoesNotExist:
            raise BookingNotFoundException(f"Booking {booking_id} not found.")

        # Applicants can only cancel their own pending bookings; staff can cancel any
        if not user.is_staff and booking.applicant != user:
            raise PermissionDeniedException("You cannot cancel another applicant's booking.")

        if booking.state == BookingState.COMPLETED:
            raise InvalidBookingStateTransitionException("Cannot cancel a completed booking.")

        old_state = booking.state
        booking.state = BookingState.CANCELLED
        if reason:
            booking.agent_notes = f"[Cancellation Reason]: {reason}"
        booking.save(update_fields=["state", "agent_notes", "updated_at"])

        AuditService.log_booking_state_changed(
            booking=booking,
            from_state=old_state,
            to_state=BookingState.CANCELLED,
            performed_by=user,
            reason=reason or "Booking cancelled",
            request=request,
        )

        # Notify applicant of cancellation (non-blocking)
        try:
            NotificationService.trigger_automated_sms(
                notification_type="BOOKING_CANCELLED",
                phone_number=booking.phone_number or booking.applicant.phone_number,
                recipient=booking.applicant,
                context={
                    "name": booking.full_name or "Applicant",
                    "reference": booking.ticket_number,
                    "service_name": "Irembo booking",
                },
                action_url="/irembo/queue",
            )
        except Exception as exc:
            logger.warning("Failed to send cancellation SMS for %s: %s", booking.ticket_number, exc)

        return booking

    @classmethod
    def get_decrypted_national_id(
        cls,
        booking: BookingApplication,
        requesting_user: User,
        request=None,
    ) -> Optional[str]:
        """
        Securely decrypt National ID for authorized administrators or the applicant themselves.
        Mandatory audit logging compliant with Rwanda Law No 058/2021.
        """
        is_owner = booking.applicant_id == requesting_user.id
        is_assigned_agent = booking.assigned_agent_id == requesting_user.id
        is_sys_admin = requesting_user.is_superuser or getattr(requesting_user, "role", None) == "SYSTEM_ADMIN"

        if not (is_owner or is_assigned_agent or is_sys_admin):
            raise PermissionDeniedException("Unauthorized to access applicant National ID.")

        nid = booking.get_decrypted_national_id()

        # Audit log citizen PII access (Rwanda Law No. 058/2021)
        if not is_owner:
            AuditService.log_nid_access(
                accessing_user=requesting_user,
                target_user=booking.applicant,
                reason=f"View National ID for booking {booking.ticket_number}",
                request=request,
            )
        return nid
