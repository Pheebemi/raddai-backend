"""
Keeps the PaymentEntry ledger in step with FeePayment.amount_paid, so every way
money can reach a payment (manual, Flutterwave verify, webhook, admin) is logged
without each code path having to remember to.
"""
from decimal import Decimal

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import FeePayment, PaymentEntry


@receiver(pre_save, sender=FeePayment)
def remember_previous_amount(sender, instance, **kwargs):
    previous = Decimal('0')
    if instance.pk:
        previous = (
            FeePayment.objects.filter(pk=instance.pk).values_list('amount_paid', flat=True).first() or Decimal('0')
        )
    instance._previous_paid = Decimal(previous)


@receiver(post_save, sender=FeePayment)
def log_money_in(sender, instance, **kwargs):
    added = Decimal(instance.amount_paid or 0) - getattr(instance, '_previous_paid', Decimal('0'))
    if added > 0:
        PaymentEntry.objects.create(
            payment=instance,
            amount=added,
            method=instance.payment_method,
            reference=instance.transaction_id,
            recorded_by=getattr(instance, '_recorded_by', None),
        )
    instance._previous_paid = Decimal(instance.amount_paid or 0)
