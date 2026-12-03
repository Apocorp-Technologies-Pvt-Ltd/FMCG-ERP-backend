# core/exceptions.py — every error reaches the screen as {"detail": "..."} (plus per-field messages for forms).
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.views import exception_handler as drf_handler


class RuleError(APIException):
    """A business rule said no (e.g. 'Record the delivery outcome first'). Shown to the user as it is."""
    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = 'This is not allowed.'
    default_code = 'rule'


class Conflict(APIException):
    """Someone else changed the record since this screen loaded it."""
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'Someone else changed this a moment ago. Reload the page and try again.'
    default_code = 'conflict'


def _first_message(data):
    if isinstance(data, dict):
        for value in data.values():
            message = _first_message(value)
            if message:
                return message
    elif isinstance(data, list):
        for value in data:
            message = _first_message(value)
            if message:
                return message
    elif data:
        return str(data)
    return ''


def exception_handler(exc, context):
    if isinstance(exc, DjangoValidationError):
        exc = ValidationError(exc.message_dict if hasattr(exc, 'error_dict') else {'detail': exc.messages})
    elif isinstance(exc, ProtectedError):
        exc = RuleError('This record is in use, so it cannot be removed. Switch it off instead.')
    response = drf_handler(exc, context)
    if response is None:
        return None
    if isinstance(response.data, dict) and 'detail' not in response.data:
        # forms: keep the per-field messages and add one sentence the screen can show on top
        response.data = {'detail': _first_message(response.data) or 'Please check the form.', 'errors': response.data}
    elif isinstance(response.data, list):
        response.data = {'detail': _first_message(response.data)}
    return response
