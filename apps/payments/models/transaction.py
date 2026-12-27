"""
apps/payments/models/transaction.py
===================================
Mobile Money payment transaction model with idempotency guarantees.
"""
from django.db import models
from django.utils.translation import gettext_lazy as _
from apps.core.models import BaseModel
from .choices import PROVIDERS, FEE_TYPES, STATUSES


class Transaction(BaseModel):
    """An individual Mobile Money payment transaction."""
    PROVIDERS = PROVIDERS
    FEE_TYPES = FEE_TYPES
    STATUSES = STATUSES

    payer = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='transactions')
    recipient_phone = models.CharField(_('Recipient Phone'), max_length=20, blank=True)
    provider = models.CharField(_('Provider'), max_length=10, choices=PROVIDERS, default='MTN')
    fee_type = models.CharField(_('Fee Type'), max_length=30, choices=FEE_TYPES)
    amount = models.DecimalField(_('Amount (RWF)'), max_digits=12, decimal_places=2)
    currency = models.CharField(_('Currency'), max_length=5, default='RWF')
    phone_number = models.CharField(_('Payer Phone'), max_length=20)
    status = models.CharField(_('Status'), max_length=15, choices=STATUSES, default='INITIATED', db_index=True)
    provider_transaction_id = models.CharField(_('Provider TX ID'), max_length=200, blank=True, unique=True, null=True)
    external_id = models.CharField(_('External ID'), max_length=120, blank=True, default='', db_index=True)
    idempotency_key = models.UUIDField(_('Idempotency Key'), unique=True)
    package_key = models.CharField(_('Package Key'), max_length=50, blank=True)
    credits_added = models.PositiveIntegerField(_('Credits Added'), default=0)
    webhook_payload = models.JSONField(_('Webhook Payload'), null=True, blank=True)
    failed_reason = models.CharField(_('Failure Reason'), max_length=500, blank=True)
    metadata = models.JSONField(_('Metadata'), null=True, blank=True)
    completed_at = models.DateTimeField(_('Completed At'), null=True, blank=True)

    class Meta(BaseModel.Meta):
        app_label = 'payments'
        verbose_name = _('Transaction')
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['payer', 'fee_type', 'status'], name='pay_tx_payer_fee_stat_idx'),
            models.Index(fields=['payer', '-created_at'], name='pay_tx_payer_created_idx'),
            models.Index(fields=['recipient_phone', 'status'], name='pay_tx_recip_stat_idx'),
            models.Index(fields=['fee_type', 'status'], name='pay_tx_fee_stat_idx'),
            models.Index(fields=['status', '-created_at'], name='pay_tx_stat_created_idx'),
            models.Index(fields=['-created_at'], name='pay_tx_created_idx'),
        ]

    def __str__(self):
        return f'[{self.provider}] {self.fee_type} — {self.amount} RWF [{self.status}]'

    @property
    def is_successful(self) -> bool:
        return self.status == 'SUCCESSFUL'
