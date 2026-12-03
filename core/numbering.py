# core/numbering.py — consecutive document numbers, one series per financial year.
#
# The number is taken inside the same database transaction that saves the document, with the counter row locked,
# so two tablets saving at the same moment never get the same number and a failed save never leaves a gap.
from django.db import IntegrityError, transaction

from .models import Sequence


def fy_label(on_date, start_month=4):
    """'26-27' for a 1 April start (the year the period starts in, then the next); '2026' for a 1 January start."""
    if start_month == 1:
        return str(on_date.year)
    start_year = on_date.year if on_date.month >= start_month else on_date.year - 1
    return f'{start_year % 100:02d}-{(start_year + 1) % 100:02d}'


def next_counter(company, series, fy=''):
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('next_counter() must run inside the transaction that saves the document')
    seq = Sequence.objects.select_for_update().filter(company=company, series=series, fy=fy).first()
    if seq is None:
        try:
            with transaction.atomic():
                Sequence.objects.create(company=company, series=series, fy=fy, last=0)
        except IntegrityError:
            pass        # another request created it a moment ago — lock and use that one
        seq = Sequence.objects.select_for_update().get(company=company, series=series, fy=fy)
    seq.last += 1
    seq.save(update_fields=['last'])
    return seq.last


def next_document_number(company, series, prefix, on_date):
    """e.g. SO/26-27/0001. With a prefix of at most 4 characters this stays within GST's 16-character limit."""
    fy = fy_label(on_date, company.fy_start_month)
    return f'{prefix}/{fy}/{next_counter(company, series, fy):04d}'
